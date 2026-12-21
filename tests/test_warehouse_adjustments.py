from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from test_fulfillment import assert_failure
from test_quotes import APPROVER, BUYER, app
from test_warehouse import (
    PATH, WAREHOUSE, accepted_receipt, approved_order, issue, line_totals, stock_in, view,
)


def adjust(client, ref, quantity, *, issue_ref="领用原单", kind="return", reason="活动未用完", headers=WAREHOUSE):
    return client.post(f"{PATH}/adjustments", headers=headers, json={
        "adjustment_ref": ref, "issue_ref": issue_ref, "kind": kind, "quantity": quantity, "reason": reason,
    })


def stock_and_issue(client):
    submission = approved_order(client)
    accepted_receipt(client, submission, "验收原单", 20)
    stocked = stock_in(client, "验收原单")
    assert stocked.is_success, stocked.text
    issued = issue(client, "领用原单", 20)
    assert issued.is_success, issued.text
    return issued.json()


def test_return_restores_stock_and_preserves_original_issue(app):
    with TestClient(app) as client:
        original = stock_and_issue(client)
        assert line_totals(original) == (20, 20, 20, 0)
        assert original["adjustments"] == []
        for role in (BUYER, APPROVER, {}):
            response = adjust(client, "无权限", 3, headers=role)
            assert response.status_code == (403 if role else 401)
        assert adjust(client, "没原因", 3, reason=" ").status_code == 422
        assert adjust(client, "数量不合法", True).status_code == 422
        assert_failure(adjust(client, "错领用单", 3, issue_ref="不存在"), 404, "warehouse_issue_not_found")

        response = adjust(client, " 退回 A ", 7, issue_ref=" 领用原单 ", reason=" 活动未用完 ")
        assert response.is_success, response.text
        adjusted = response.json()
        assert line_totals(adjusted) == (20, 20, 13, 7)
        assert adjusted["movements"] == original["movements"]
        [entry] = adjusted["adjustments"]
        assert entry == {
            "adjustment_ref": "退回 A", "issue_ref": "领用原单", "kind": "return", "line_id": "BAG",
            "quantity": 7, "reason": "活动未用完", "recorded_at": entry["recorded_at"],
        }
        assert datetime.fromisoformat(entry["recorded_at"]).tzinfo is not None
        assert adjust(client, "退回 A", 7).json() == adjusted
        assert_failure(adjust(client, "退回 A", 6), 409, "warehouse_adjustment_ref_conflict")
        assert_failure(adjust(client, "退回 A", 7, reason="与原原因不同"), 409, "warehouse_adjustment_ref_conflict")
        assert_failure(adjust(client, "退多", 14), 409, "warehouse_return_exceeds_issue")
        assert_failure(adjust(client, "退后冲销", 20, kind="void"), 409, "warehouse_void_not_allowed")
        assert view(client, APPROVER) == adjusted

        reissued = issue(client, "再次领用", 7)
        assert reissued.is_success, reissued.text
        assert line_totals(reissued.json()) == (20, 20, 20, 0)
        assert adjust(client, "退回 A", 7).json() == reissued.json()


def test_void_requires_full_original_with_no_prior_adjustment(app):
    with TestClient(app) as client:
        assert_failure(adjust(client, "先冲销", 20, kind="void"), 409, "warehouse_not_approved")
        original = stock_and_issue(client)
        assert_failure(adjust(client, "部分冲销", 10, kind="void"), 409, "warehouse_void_not_allowed")
        assert view(client) == original
        response = adjust(client, "全部冲销", 20, kind="void", reason="重复录入")
        assert response.is_success, response.text
        voided = response.json()
        assert line_totals(voided) == (20, 20, 0, 20)
        assert voided["movements"] == original["movements"]
        assert voided["adjustments"][0]["kind"] == "void"
        assert adjust(client, "全部冲销", 20, kind="void", reason="重复录入").json() == voided
        assert_failure(adjust(client, "重复冲销", 20, kind="void"), 409, "warehouse_void_not_allowed")
        assert_failure(adjust(client, "已冲销再退", 1), 409, "warehouse_return_exceeds_issue")
        assert view(client, BUYER) == voided


def test_concurrent_returns_cannot_exceed_original_issue(app):
    with TestClient(app) as client:
        stock_and_issue(client)
        barrier = Barrier(2, timeout=5)

        def return_batch(ref):
            barrier.wait()
            return adjust(client, ref, 14)

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(return_batch, ("并发退回 A", "并发退回 B")))
        assert sorted(response.status_code for response in responses) == [200, 409]
        assert_failure(next(response for response in responses if not response.is_success),
                       409, "warehouse_return_exceeds_issue")
        snapshot = view(client)
        assert line_totals(snapshot) == (20, 20, 6, 14)
        assert len(snapshot["adjustments"]) == 1


def test_adjustment_upgrade_preserves_0004_issue_history(tmp_path):
    from backend.main import create_app
    from backend.seed import seed
    from backend.storage import database, warehouse_movements

    url = f"sqlite:///{(tmp_path / 'before_adjustments.db').as_posix()}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0004")
    seed(url)
    with TestClient(create_app(url)) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "已验收", 20)

    engine = database(url)
    try:
        with engine.begin() as connection:
            common = {"submission_id": submission, "line_id": "BAG", "actor": "campus-warehouse"}
            connection.execute(warehouse_movements.insert().values(
                **common, kind="in", reference="已验收", receipt_ref="已验收",
                quantity=20, recorded_at="2026-12-18T10:00:00+08:00",
            ))
            connection.execute(warehouse_movements.insert().values(
                **common, kind="out", reference="领用原单", recipient="活动组",
                quantity=12, recorded_at="2026-12-18T11:00:00+08:00",
            ))
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    with TestClient(create_app(url)) as client:
        original = view(client)
        assert line_totals(original) == (20, 20, 12, 8)
        assert original["adjustments"] == []
        assert [entry["reference"] for entry in original["movements"]] == ["已验收", "领用原单"]
        response = adjust(client, "退回旧单", 7)
        assert response.is_success, response.text
        assert line_totals(response.json()) == (20, 20, 5, 15)
        assert response.json()["movements"] == original["movements"]
