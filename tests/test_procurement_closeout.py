from contextlib import closing
from sqlite3 import connect

from fastapi.testclient import TestClient

from test_fulfillment import assert_failure, view as fulfillment
from test_quotes import APPROVER, BUYER, app, create_quote, decide, quotation, save, submit
from test_warehouse import accepted_receipt, issue, line_totals, stock_in, view as warehouse
from test_warehouse_adjustments import adjust


def test_quote_commit_lock_fails_before_success_and_can_be_retried(app, tmp_path):
    path = "/api/requisitions/REQ-001/quotes"
    data = {"vendor": "模拟锁冲突", "message": "模拟报价"}
    with TestClient(app, raise_server_exceptions=False) as client:
        with closing(connect(tmp_path / "campus.db")) as reader:
            reader.execute("BEGIN")
            assert reader.execute("SELECT count(*) FROM quotes").fetchone() == (0,)
            assert_failure(client.post(path, headers=BUYER, json=data), 503, "database_busy")
            reader.rollback()
            assert reader.execute("SELECT count(*) FROM quotes").fetchone() == (0,)

        result = client.post(path, headers=BUYER, json=data)
        assert result.status_code == 201
        evaluations = client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).json()
        assert [row["vendor"] for row in evaluations] == [data["vendor"]]


def test_procurement_from_supplier_quotes_to_activity_handoff(app):
    with TestClient(app) as client:
        packaged = create_quote(client, "甲")
        assert save(client, packaged, quotation(
            packaged["message_id"], bag_price=1000, pack=50, freight=0, accept_extra=True,
        ))["total"] == 112000
        late = create_quote(client, "乙")
        assert save(client, late, quotation(
            late["message_id"], bag_price=900, freight=0, late=True,
        ))["status"] == "infeasible"

        selected = create_quote(client, "丙")
        assert save(client, selected, quotation(selected["message_id"]))["status"] == "needs_confirmation"
        message = client.post(f"/api/quotes/{selected['id']}/messages", headers=BUYER, json={
            "message": "寄到学校运费35元，原条件不变。",
        })
        assert message.status_code == 201
        terms = {**quotation(selected["message_id"], freight=3500), "freight_source": message.json()["message_id"]}
        evaluated = save(client, selected, terms)
        assert (evaluated["status"], evaluated["total"]) == ("feasible", 87500)

        drafts = "/api/requisitions/REQ-001/drafts"
        response = client.post(drafts, headers=BUYER, json={
            "quote_id": selected["id"], "quote_version_id": evaluated["version_id"],
        })
        assert response.status_code == 201
        draft = response.json()
        submitted = submit(client, draft, evaluated["version_id"])
        assert submitted.is_success
        submission_id = submitted.json()["submission_id"]
        assert fulfillment(client)["plan"] is None
        assert decide(client, draft, submission_id, headers=BUYER).status_code == 403
        assert decide(client, draft, submission_id).is_success

        accepted_receipt(client, submission_id, "R-BAG-01", 20)
        assert fulfillment(client)["plan"]["status"] == "partial"
        assert_failure(issue(client, "L-EARLY", 1), 409, "warehouse_insufficient_stock")
        assert stock_in(client, "R-BAG-01").is_success
        accepted_receipt(client, submission_id, "R-BAG-02", 40)
        accepted_receipt(client, submission_id, "R-BADGE", 60, line="BADGE")
        assert fulfillment(client)["plan"]["status"] == "received"
        assert stock_in(client, "R-BAG-02").is_success
        assert stock_in(client, "R-BADGE").is_success

        assert issue(client, "L-BAG", 50).is_success
        assert issue(client, "L-MISTAKE", 4).is_success
        assert issue(client, "L-BADGE", 60, line="BADGE").is_success
        assert adjust(client, "A-RETURN", 5, issue_ref="L-BAG").is_success
        assert adjust(client, "A-VOID", 4, issue_ref="L-MISTAKE", kind="void").is_success
        final = warehouse(client, APPROVER)
        assert line_totals(final) == (60, 60, 45, 15)
        assert line_totals(final, "BADGE") == (60, 60, 60, 0)
        assert [row["reference"] for row in final["movements"] if row["kind"] == "out"] == [
            "L-BAG", "L-MISTAKE", "L-BADGE",
        ]
        assert [row["kind"] for row in final["adjustments"]] == ["return", "void"]

        impact = "/api/requisitions/REQ-001/delivery-impact"
        sample = client.get(impact + "/scenarios", headers=APPROVER).json()
        trial = client.post(impact, headers=APPROVER, json={"scenario": "baseline", "commitments": sample["commitments"]})
        assert trial.is_success
        assert warehouse(client, APPROVER) == final
        approved = client.get(f"/api/drafts/{draft['id']}", headers=APPROVER).json()
        assert approved["submissions"][0]["snapshot"] == submitted.json()["snapshot"]
