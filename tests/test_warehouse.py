from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from test_fulfillment import approve, assert_failure, record
from test_quotes import APPROVER, BUYER, app, make_draft


PATH = "/api/requisitions/REQ-001/warehouse"
WAREHOUSE = {"Authorization": "Bearer campus-warehouse"}
EMPTY = {"lines": [], "pending": [], "movements": [], "adjustments": []}


def view(client, headers=WAREHOUSE):
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def stock_in(client, ref, headers=WAREHOUSE):
    return client.post(f"{PATH}/stock-in", headers=headers, json={"receipt_ref": ref})


def issue(client, ref, quantity, *, line="BAG", recipient="活动组张同学", headers=WAREHOUSE):
    return client.post(f"{PATH}/issues", headers=headers, json={
        "issue_ref": ref, "line_id": line, "quantity": quantity, "recipient": recipient,
    })


def approved_order(client):
    _, draft = make_draft(client, "校园模拟供应商")
    return approve(client, draft)


def accepted_receipt(client, submission, ref, quantity, *, line="BAG"):
    response = record(client, submission, ref, quantity, line=line)
    assert response.is_success, response.text


def line_totals(snapshot, line="BAG"):
    row = next(row for row in snapshot["lines"] if row["line_id"] == line)
    return tuple(row[key] for key in ("received_quantity", "stocked_quantity", "issued_quantity", "available_quantity"))


def test_warehouse_write_roles_and_input_validation(app):
    with TestClient(app) as client:
        assert client.get(PATH).status_code == 401
        assert view(client) == EMPTY
        assert_failure(stock_in(client, "不存在"), 409, "warehouse_not_approved")
        assert_failure(issue(client, "领单", 1), 409, "warehouse_not_approved")
        submission = approved_order(client)
        accepted_receipt(client, submission, "验收 A", 20)
        snapshot = view(client)
        assert view(client, BUYER) == view(client, APPROVER) == snapshot
        for role in (BUYER, APPROVER):
            assert_failure(stock_in(client, "验收 A", role), 403, "warehouse_required")
            assert_failure(issue(client, "领单", 1, headers=role), 403, "warehouse_required")
        assert record(client, submission, "无权限收货", 1, headers=WAREHOUSE).status_code == 403
        assert_failure(stock_in(client, "不存在"), 404, "warehouse_receipt_not_found")
        assert stock_in(client, "  ").status_code == 422
        assert_failure(issue(client, "领单", 1, line="UNKNOWN"), 404, "warehouse_line_not_found")
        assert issue(client, "领单", 1, recipient="  ").status_code == 422
        for quantity in (0, -1, 1.5, True):
            assert issue(client, "领单", quantity).status_code == 422
        assert view(client) == snapshot


def test_warehouse_stock_and_issue_history_preserve_source_and_balance(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "验收 A", 20)
        accepted_receipt(client, submission, "验收 B", 15)
        accepted_receipt(client, submission, "验收 C", 12, line="BADGE")
        initial = view(client)
        assert line_totals(initial) == (35, 0, 0, 0)
        assert {(row["receipt_ref"], row["line_id"], row["quantity"]) for row in initial["pending"]} == {
            ("验收 A", "BAG", 20), ("验收 B", "BAG", 15), ("验收 C", "BADGE", 12),
        }
        assert_failure(issue(client, "领单 A", 1), 409, "warehouse_insufficient_stock")

        response = stock_in(client, "  验收 A  ")
        assert response.is_success, response.text
        stocked = response.json()
        assert line_totals(stocked) == (35, 20, 0, 20)
        assert stock_in(client, "验收 A").json() == stocked
        assert stock_in(client, "验收 C").is_success
        assert_failure(issue(client, "领单 A", 21), 409, "warehouse_insufficient_stock")

        response = issue(client, "  领单 A  ", 20, recipient="  活动组张同学  ")
        assert response.is_success, response.text
        after = response.json()
        assert line_totals(after) == (35, 20, 20, 0)
        assert line_totals(after, "BADGE") == (12, 12, 0, 12)
        assert after["pending"] == [{"receipt_ref": "验收 B", "line_id": "BAG", "quantity": 15}]
        assert issue(client, "领单 A", 20).json() == after
        assert_failure(issue(client, "领单 A", 19), 409, "warehouse_issue_ref_conflict")
        assert_failure(issue(client, "领单 A", 20, recipient="活动组李同学"), 409, "warehouse_issue_ref_conflict")
        assert stock_in(client, "验收 A").json() == after
        assert [(row["kind"], row["reference"], row["line_id"], row["quantity"], row["recipient"])
                for row in after["movements"]] == [
            ("in", "验收 A", "BAG", 20, None),
            ("in", "验收 C", "BADGE", 12, None),
            ("out", "领单 A", "BAG", 20, "活动组张同学"),
        ]
        assert all(row["recorded_at"] for row in after["movements"])
    with TestClient(app) as client:
        assert view(client, APPROVER) == after


def test_concurrent_warehouse_operations_cannot_double_stock_or_overissue(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "验收并发", 20)
        barrier = Barrier(2, timeout=5)

        def stock_duplicate(_):
            barrier.wait()
            return stock_in(client, "验收并发")

        with ThreadPoolExecutor(2) as pool:
            stocked = list(pool.map(stock_duplicate, range(2)))
        assert all(result.is_success for result in stocked), [result.text for result in stocked]
        assert line_totals(view(client)) == (20, 20, 0, 20)

        def issue_distinct(ref):
            barrier.wait()
            return issue(client, ref, 15)

        with ThreadPoolExecutor(2) as pool:
            issued = list(pool.map(issue_distinct, ("领单并发 A", "领单并发 B")))
        assert sum(result.is_success for result in issued) == 1, [result.text for result in issued]
        rejected = next(result for result in issued if not result.is_success)
        assert_failure(rejected, 409, "warehouse_insufficient_stock")
        final = view(client)
        assert line_totals(final) == (20, 20, 15, 5)
        assert [row["kind"] for row in final["movements"]] == ["in", "out"]


def test_warehouse_upgrade_keeps_legacy_receipts_pending_until_stocked(tmp_path):
    from backend.main import create_app
    from backend.seed import seed

    url = f"sqlite:///{(tmp_path / 'before_warehouse.db').as_posix()}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0003")
    seed(url)
    with TestClient(create_app(url)) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "已有收货", 17)

    command.upgrade(config, "head")
    with TestClient(create_app(url)) as client:
        snapshot = view(client)
        assert line_totals(snapshot) == (17, 0, 0, 0)
        assert snapshot["pending"] == [{"receipt_ref": "已有收货", "line_id": "BAG", "quantity": 17}]
        assert snapshot["movements"] == []
        response = stock_in(client, "已有收货")
        assert response.is_success, response.text
        assert line_totals(response.json()) == (17, 17, 0, 17)
