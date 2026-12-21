from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from test_fulfillment import assert_failure, view as receiving
from test_quotes import APPROVER, BUYER, app
from test_warehouse import WAREHOUSE, accepted_receipt, approved_order, stock_in, view as warehouse


PATH = "/api/requisitions/REQ-001/supplier-exceptions"


def open_case(client, submission, ref, quantity, *, line="BAG", kind="damage", note="清点发现破损", headers=BUYER):
    return client.post(PATH, headers=headers, json={
        "submission_id": submission, "exception_ref": ref, "line_id": line,
        "kind": kind, "quantity": quantity, "note": note,
    })


def replacement(client, submission, exception_ref, receipt_ref, headers=BUYER):
    return client.post(PATH + "/replacements", headers=headers, json={
        "submission_id": submission, "exception_ref": exception_ref, "receipt_ref": receipt_ref,
    })


def snapshot(client, headers=BUYER):
    response = client.get(PATH, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def cases_by_ref(state):
    return {case["exception_ref"]: case for case in state["exceptions"]}


def test_supplier_exception_requires_approved_snapshot_and_buyer_to_write(app):
    with TestClient(app) as client:
        assert client.get(PATH).status_code == 401
        assert snapshot(client, APPROVER) == {
            "submission_id": None, "lines": [], "exceptions": [], "available_receipts": [],
        }
        assert_failure(open_case(client, 1, "D1", 1), 409, "supplier_exception_not_approved")
        submission = approved_order(client)
        initial = snapshot(client)
        assert initial["submission_id"] == submission
        for headers in (APPROVER, WAREHOUSE):
            assert snapshot(client, headers) == initial
            assert_failure(open_case(client, submission, "D1", 1, headers=headers), 403, "buyer_required")
            assert_failure(replacement(client, submission, "D1", "R1", headers), 403, "buyer_required")
        assert_failure(open_case(client, submission + 1, "D1", 1), 409, "supplier_exception_version_conflict")
        assert_failure(open_case(client, submission, "D1", 1, line="UNKNOWN"), 404, "supplier_exception_line_not_found")
        for quantity in (True, -1, 0, 1.5):
            assert open_case(client, submission, "D1", quantity).status_code == 422
        assert open_case(client, submission, "D1", 1, note="  ").status_code == 422
        assert snapshot(client) == initial


def test_open_exception_reserves_only_unreceived_quantities_and_retries_by_reference(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "R0", 50)
        opened = open_case(client, submission, " D1 ", 7, note=" 清点发现破损 ")
        assert opened.is_success, opened.text
        assert open_case(client, submission, "D1", 7).json() == opened.json()
        assert_failure(open_case(client, submission, "D1", 6), 409, "supplier_exception_ref_conflict")
        assert_failure(open_case(client, submission, "D2", 4), 409, "supplier_exception_exceeds_unreceived")
        second = open_case(client, submission, "D2", 3, kind="shortage")
        assert second.is_success, second.text
        assert open_case(client, submission, "D1", 7).json() == second.json()
        by_ref = cases_by_ref(second.json())
        assert [(by_ref[key]["kind"], by_ref[key]["remaining_quantity"]) for key in ("D1", "D2")] == [
            ("damage", 7), ("shortage", 3),
        ]
        assert open_case(client, submission, "D3", 60, line="BADGE").is_success


def test_replacement_preserves_accepted_receipt_and_warehouse_history(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "R-OLD", 20)
        assert open_case(client, submission, "D1", 8).is_success
        assert open_case(client, submission, "D2", 7, kind="shortage").is_success
        assert_failure(replacement(client, submission, "D1", "R-OLD"), 409, "supplier_replacement_receipt_ineligible")
        assert_failure(replacement(client, submission, "D1", "R-MISSING"), 404, "supplier_replacement_receipt_not_found")
        accepted_receipt(client, submission, "R-BADGE", 4, line="BADGE")
        accepted_receipt(client, submission, "R-LARGE", 10)
        assert_failure(replacement(client, submission, "D1", "R-BADGE"), 409, "supplier_replacement_receipt_ineligible")
        assert_failure(replacement(client, submission, "D1", "R-LARGE"), 409, "supplier_replacement_receipt_ineligible")

        accepted_receipt(client, submission, "R-PART", 3)
        assert stock_in(client, "R-PART").is_success
        before_receiving, before_warehouse = receiving(client), warehouse(client)
        pending = snapshot(client)
        assert pending["available_receipts"] == [{"receipt_ref": "R-PART", "line_id": "BAG", "quantity": 3}]
        assert cases_by_ref(pending)["D1"]["eligible_receipt_refs"] == ["R-PART"]
        linked = replacement(client, submission, "D1", " R-PART ")
        assert linked.is_success, linked.text
        initial_case = cases_by_ref(linked.json())["D1"]
        assert initial_case["remaining_quantity"] == 5
        assert initial_case["replacements"] == [{"receipt_ref": "R-PART", "quantity": 3}]
        assert_failure(replacement(client, submission, "D2", "R-PART"), 409, "supplier_replacement_receipt_conflict")
        assert receiving(client) == before_receiving
        assert warehouse(client) == before_warehouse

        accepted_receipt(client, submission, "R-FINAL", 5)
        closed = replacement(client, submission, "D1", "R-FINAL")
        assert closed.is_success, closed.text
        assert cases_by_ref(closed.json())["D1"]["remaining_quantity"] == 0
        assert replacement(client, submission, "D1", "R-PART").json() == closed.json()
        assert snapshot(client, APPROVER) == closed.json()


def test_complete_receiving_does_not_resolve_exception_until_receipt_is_linked(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "R-FIRST", 40)
        assert open_case(client, submission, "S1", 20, kind="shortage").is_success
        accepted_receipt(client, submission, "R-8", 8)
        assert replacement(client, submission, "S1", "R-8").is_success
        accepted_receipt(client, submission, "R-12", 12)
        accepted_receipt(client, submission, "R-BADGE", 60, line="BADGE")

        assert receiving(client)["plan"]["status"] == "received"
        pending = snapshot(client, APPROVER)
        assert all(line["remaining_quantity"] == 0 for line in pending["lines"])
        assert cases_by_ref(pending)["S1"]["remaining_quantity"] == 12
        before = warehouse(client)
        linked = replacement(client, submission, "S1", "R-12")
        assert linked.is_success
        assert cases_by_ref(linked.json())["S1"]["remaining_quantity"] == 0
        assert warehouse(client) == before


def test_parallel_exception_registrations_cannot_reserve_same_unreceived_units(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "R0", 50)
        ready = Barrier(2, timeout=5)

        def register(ref):
            ready.wait()
            return open_case(client, submission, ref, 8)

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(register, ("D1", "D2")))
        assert sorted(response.status_code for response in responses) == [200, 409]
        assert_failure(next(response for response in responses if not response.is_success),
                       409, "supplier_exception_exceeds_unreceived")
        assert sum(case["remaining_quantity"] for case in snapshot(client)["exceptions"]) == 8


def test_parallel_replacements_cannot_use_one_receipt_twice(app):
    with TestClient(app) as client:
        submission = approved_order(client)
        assert open_case(client, submission, "D1", 10).is_success
        assert open_case(client, submission, "D2", 10, kind="shortage").is_success
        accepted_receipt(client, submission, "R-NEW", 10)
        ready = Barrier(2, timeout=5)

        def link(ref):
            ready.wait()
            return replacement(client, submission, ref, "R-NEW")

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(link, ("D1", "D2")))
        assert sorted(response.status_code for response in responses) == [200, 409]
        assert_failure(next(response for response in responses if not response.is_success),
                       409, "supplier_replacement_receipt_conflict")
        state = snapshot(client)
        assert sorted(case["remaining_quantity"] for case in state["exceptions"]) == [0, 10]
        assert state["available_receipts"] == []


def test_migration_retains_receipts_and_only_post_opening_receipt_can_be_linked(tmp_path):
    from backend.main import create_app
    from backend.seed import seed

    url = f"sqlite:///{(tmp_path / 'before_supplier_exceptions.db').as_posix()}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0005")
    seed(url)
    with TestClient(create_app(url)) as client:
        submission = approved_order(client)
        accepted_receipt(client, submission, "R-LEGACY", 20)
        previous_receiving = receiving(client)
        previous_warehouse = warehouse(client)

    command.upgrade(config, "head")
    with TestClient(create_app(url)) as client:
        assert receiving(client) == previous_receiving
        assert warehouse(client) == previous_warehouse
        assert snapshot(client)["exceptions"] == []
        assert open_case(client, submission, "D1", 20).is_success
        assert_failure(replacement(client, submission, "D1", "R-LEGACY"), 409,
                       "supplier_replacement_receipt_ineligible")
        accepted_receipt(client, submission, "R-NEW", 20)
        assert replacement(client, submission, "D1", "R-NEW").is_success
