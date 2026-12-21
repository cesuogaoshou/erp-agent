from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from test_quotes import APPROVER, BUYER, app, create_quote, decide, make_draft, quotation, save, submit


PATH = "/api/requisitions/REQ-001/fulfillment"
EMPTY = {"plan": None, "lines": [], "receipts": []}


def record(client, submission, ref, quantity, *, line="BAG", headers=BUYER):
    return client.post(f"{PATH}/receipts", headers=headers, json={
        "submission_id": submission, "receipt_ref": ref, "line_id": line, "quantity": quantity,
    })


def view(client, headers=BUYER):
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def approve(client, draft):
    response = submit(client, draft, draft["quote_version_id"])
    assert response.status_code == 200, response.text
    submission = response.json()["submission_id"]
    result = decide(client, draft, submission)
    assert result.status_code == 200, result.text
    return submission


def assert_failure(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code


def test_receiving_requires_approval_and_buyer(app):
    with TestClient(app) as client:
        assert client.get(PATH).status_code == 401
        assert view(client) == EMPTY
        _, draft = make_draft(client, "甲")
        pending = submit(client, draft, draft["quote_version_id"]).json()["submission_id"]
        assert view(client, APPROVER) == EMPTY
        assert_failure(record(client, pending, "进货1", 20), 409, "fulfillment_not_approved")
        assert decide(client, draft, pending, "rejected", reason="请复核规格").status_code == 200
        assert view(client) == EMPTY

        _, draft = make_draft(client, "乙")
        approved = approve(client, draft)
        assert view(client, APPROVER)["plan"]["submission_id"] == approved
        assert record(client, approved, "进货1", 20, headers=APPROVER).status_code == 403
        assert_failure(record(client, pending, "进货1", 20), 409, "fulfillment_version_conflict")
        response = record(client, approved, "进货1", 20, line="OTHER")
        assert response.status_code in (404, 422), response.text
        assert response.json()["detail"]["code"] == "receipt_line_not_found"
        for quantity in (0, -1, 1.5, True):
            assert record(client, approved, "进货1", quantity).status_code == 422
        assert view(client)["receipts"] == []


def test_receiving_tracks_approved_quantity_and_idempotent_history(app):
    with TestClient(app) as client:
        quote = create_quote(client, "校园文创")
        version = save(client, quote, quotation(
            quote["message_id"], bag_price=700, pack=50, freight=0, accept_extra=True,
        ))
        assert version["status"] == "feasible"
        response = client.post("/api/requisitions/REQ-001/drafts", headers=BUYER, json={
            "quote_id": quote["id"], "quote_version_id": version["version_id"],
        })
        assert response.status_code == 201, response.text
        submission = approve(client, response.json())

        initial = view(client)
        assert initial["plan"] == {
            "submission_id": submission, "vendor": "校园文创", "status": "awaiting_receipt",
        }
        by_line = {row["line_id"]: row for row in initial["lines"]}
        assert by_line["BAG"]["ordered_quantity"] == 100
        assert by_line["BAG"]["remaining_quantity"] == 100
        assert by_line["BAG"]["received_quantity"] == 0
        assert by_line["BAG"]["unit"] == "个"
        assert datetime.fromisoformat(by_line["BAG"]["promised_arrival_at"]) == datetime.fromisoformat(
            "2026-12-18T12:00:00+08:00"
        )

        response = record(client, submission, "  批次 A  ", 40)
        assert response.is_success, response.text
        partial = response.json()
        assert partial["plan"]["status"] == "partial"
        assert len(partial["receipts"]) == 1
        assert partial["receipts"][0]["receipt_ref"] == "批次 A"
        assert datetime.fromisoformat(partial["receipts"][0]["recorded_at"]).tzinfo is not None
        assert record(client, submission, "批次 A", 40).json() == partial
        assert_failure(record(client, submission, "批次 A", 35), 409, "receipt_ref_conflict")
        assert_failure(record(client, submission, "批次 A", 40, line="BADGE"), 409, "receipt_ref_conflict")
        assert_failure(record(client, submission, "超收", 61), 409, "receipt_exceeds_remaining")
        assert view(client) == partial

        response = record(client, submission, "批次 B", 60)
        assert response.is_success, response.text
        assert response.json()["plan"]["status"] == "partial"
        response = record(client, submission, "批次 C", 60, line="BADGE")
        assert response.is_success, response.text
        complete = response.json()
        assert complete["plan"]["status"] == "received"
        assert all(row["remaining_quantity"] == 0 for row in complete["lines"])
        assert [row["receipt_ref"] for row in complete["receipts"]] == ["批次 A", "批次 B", "批次 C"]
        assert record(client, submission, "批次 A", 40).json() == complete
        assert_failure(record(client, submission, "批次 D", 1), 409, "receipt_exceeds_remaining")

    with TestClient(app) as client:
        assert view(client, APPROVER) == complete


def test_concurrent_receipts_cannot_exceed_approved_quantity(app):
    with TestClient(app) as client:
        _, draft = make_draft(client, "甲")
        submission = approve(client, draft)
        barrier = Barrier(2, timeout=5)

        def attempt(ref):
            barrier.wait()
            return record(client, submission, ref, 40)

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(attempt, ("并发1", "并发2")))
        winners = [item for item in responses if item.is_success]
        assert len(winners) == 1, [item.text for item in responses]
        assert_failure(next(item for item in responses if not item.is_success),
                       409, "receipt_exceeds_remaining")
        result = view(client)
        assert len(result["receipts"]) == 1
        bag = next(row for row in result["lines"] if row["line_id"] == "BAG")
        assert (bag["received_quantity"], bag["remaining_quantity"]) == (40, 20)


def test_migration_reads_approval_created_before_receipt_ledger(tmp_path):
    from backend.main import create_app
    from backend.seed import seed
    from backend.storage import database, requisitions

    url = f"sqlite:///{(tmp_path / 'before_receipts.db').as_posix()}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0002")
    seed(url)
    with TestClient(create_app(url)) as client:
        _, draft = make_draft(client, "历史供应商")
        submission = approve(client, draft)

    # Simulate later master-data drift that is unavailable through the demo's public API.
    engine = database(url)
    try:
        with engine.begin() as connection:
            requisition = requisitions.c.id == "REQ-001"
            lines = connection.scalar(select(requisitions.c.lines).where(requisition))
            lines[0] = {**lines[0], "name": "新名称", "quantity": 75}
            connection.execute(requisitions.update().where(requisition).values(lines=lines))
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    with TestClient(create_app(url)) as client:
        snapshot = view(client, APPROVER)
        assert snapshot["plan"] == {
            "submission_id": submission, "vendor": "历史供应商", "status": "awaiting_receipt",
        }
        assert [row["ordered_quantity"] for row in snapshot["lines"]] == [60, 60]
        assert snapshot["lines"][0]["name"] == "定制帆布袋"
        assert snapshot["receipts"] == []
        response = record(client, submission, "旧单收货", 15)
        assert response.is_success, response.text
        assert response.json()["plan"]["status"] == "partial"
