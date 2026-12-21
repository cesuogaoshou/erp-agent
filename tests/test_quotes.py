from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest


BUYER = {"Authorization": "Bearer campus-buyer"}
APPROVER = {"Authorization": "Bearer campus-approver"}


@pytest.fixture
def app(tmp_path):
    from backend.main import create_app
    from backend.seed import seed

    url = f"sqlite:///{(tmp_path / 'campus.db').as_posix()}"
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    seed(url)
    seed(url)
    return create_app(url)


def create_quote(client, vendor):
    response = client.post("/api/requisitions/REQ-001/quotes", headers=BUYER,
                           json={"vendor": vendor, "message": f"{vendor}原始报价"})
    assert response.status_code == 201, response.text
    return response.json()


def quotation(message_id, *, bag_price=1100, pack=1, freight=None, late=False,
              confirmed=True, accept_extra=False):
    def line(price, multiple, arrival):
        return dict(unit_price=price, available_quantity=100, package_multiple=multiple,
                    arrival_at=arrival, sources={key: message_id for key in
                    ("unit_price", "available_quantity", "package_multiple", "arrival_at")})

    return dict(
        confirmed=confirmed, accept_extra=accept_extra, freight=freight,
        freight_source=message_id if freight is not None else None,
        lines={
            "BAG": line(bag_price, pack, "2026-12-18T12:00:00+08:00"),
            "BADGE": line(300 if bag_price == 1100 else 200, 1,
                          "2026-12-19T10:00:00+08:00" if late else "2026-12-18T12:00:00+08:00"),
        },
    )


def save(client, quote, payload):
    response = client.post(f"/api/quotes/{quote['id']}/versions", headers=BUYER, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_campus_workflow(app):
    with TestClient(app) as client:
        req = client.get("/api/requisitions/REQ-001", headers=BUYER).json()
        assert req["budget"] == 90000
        assert [line["quantity"] for line in req["lines"]] == [60, 60]
        a, b, c = [create_quote(client, vendor) for vendor in ("甲", "乙", "丙")]
        result = save(client, a, quotation(a["message_id"], bag_price=1000, pack=50, freight=0))
        assert (result["status"], result["total"], result["budget_difference"]) == (
            "infeasible", 112000, -22000)
        result = save(client, b, quotation(b["message_id"], bag_price=900, freight=0, late=True))
        assert (result["status"], result["total"]) == ("infeasible", 66000)
        assert result["lines"]["BADGE"]["reasons"] == ["late_arrival"]
        original = quotation(c["message_id"])
        result = save(client, c, original)
        assert (result["status"], result["total"], result["subtotal"]) == (
            "needs_confirmation", None, 84000)
        response = client.post(f"/api/quotes/{c['id']}/messages", headers=BUYER,
                               json={"message": "运费35元，原价及到货时间不变"})
        assert response.status_code == 201
        updated = {**original, "freight": 3500, "freight_source": response.json()["message_id"]}
        assert save(client, c, {**updated, "confirmed": False})["status"] == "needs_confirmation"
        final = save(client, c, updated)
        assert (final["status"], final["total"], final["freight_source"]) == (
            "feasible", 87500, response.json()["message_id"])
    with TestClient(app) as client:
        results = client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).json()
        assert {row["vendor"]: row["status"] for row in results} == {
            "甲": "infeasible", "乙": "infeasible", "丙": "feasible"}


def test_confirmation_and_boundaries(app):
    with TestClient(app) as client:
        c = create_quote(client, "丙")
        assert save(client, c, quotation(c["message_id"], freight=6000))["status"] == "feasible"
        assert save(client, c, quotation(c["message_id"], freight=6100))["budget_difference"] == -100
        payload = quotation(c["message_id"], freight=3500)
        payload["lines"]["BADGE"]["arrival_at"] = None
        assert save(client, c, payload)["status"] == "needs_confirmation"
        payload["lines"]["BADGE"]["package_multiple"] = None
        assert "missing_package_multiple" in save(client, c, payload)["lines"]["BADGE"]["reasons"]
        payload = quotation(c["message_id"], bag_price=700, pack=50, freight=0)
        result = save(client, c, payload)
        assert (result["status"], result["total"], result["lines"]["BAG"]["purchase_quantity"]) == (
            "needs_confirmation", 82000, 100)
        assert save(client, c, {**payload, "accept_extra": True})["status"] == "feasible"


def test_identity_and_evidence_are_checked(app):
    with TestClient(app) as client:
        path = "/api/requisitions/REQ-001"
        assert client.get(path).status_code == 401
        assert client.post(path + "/quotes", headers=APPROVER,
                           json={"vendor": "甲", "message": "报价"}).status_code == 403
        assert client.get("/api/requisitions/missing", headers=BUYER).status_code == 404
        a, b = [create_quote(client, vendor) for vendor in ("甲", "乙")]
        response = client.post(f"/api/quotes/{a['id']}/versions", headers=BUYER,
                               json=quotation(b["message_id"], freight=0))
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "invalid_source"


def make_draft(client, vendor):
    quote = create_quote(client, vendor)
    version = save(client, quote, quotation(quote["message_id"], freight=3500))
    response = client.post("/api/requisitions/REQ-001/drafts", headers=BUYER,
                           json={"quote_id": quote["id"], "quote_version_id": version["version_id"]})
    assert response.status_code == 201, response.text
    return quote, response.json()


def submit(client, draft, version):
    return client.post(f"/api/drafts/{draft['id']}/submit", headers=BUYER,
                       json={"quote_version_id": version})


def decide(client, draft, version, decision="approved", headers=APPROVER, reason=None):
    return client.post(f"/api/drafts/{draft['id']}/decision", headers=headers,
                       json={"submission_id": version, "decision": decision, "reason": reason})


def test_quote_change_and_stale_approval(app):
    with TestClient(app) as client:
        quote, draft = make_draft(client, "丙")
        initial = submit(client, draft, draft["quote_version_id"])
        assert initial.status_code == 200, initial.text
        old = initial.json()["submission_id"]
        assert decide(client, draft, old, headers=BUYER).status_code == 403
        posted = client.post(f"/api/quotes/{quote['id']}/messages", headers=BUYER,
                             json={"message": "更正运费为80元"})
        assert posted.status_code == 201
        path = f"/api/drafts/{draft['id']}"
        assert client.get(path, headers=APPROVER).json()["status"] == "pending"
        save(client, quote, quotation(quote["message_id"], freight=8000, confirmed=False))
        assert client.get(path, headers=APPROVER).json()["status"] == "pending"
        version = save(client, quote, {**quotation(quote["message_id"], freight=8000),
                                      "freight_source": posted.json()["message_id"]})
        assert client.get(path, headers=APPROVER).json()["status"] == "needs_recheck"
        assert decide(client, draft, old).status_code == 409
        assert submit(client, draft, version["version_id"]).status_code == 409
        version = save(client, quote, quotation(quote["message_id"], freight=5000))
        retried = submit(client, draft, version["version_id"])
        assert retried.status_code == 200, retried.text
        new = retried.json()["submission_id"]
        assert new != old
        assert decide(client, draft, old).status_code == 409
        assert decide(client, draft, new).status_code == 200
        assert decide(client, draft, new, "rejected", reason="late").status_code == 409
        history = client.get(path, headers=APPROVER).json()["submissions"]
        assert [item["snapshot"]["total"] for item in history] == [87500, 89000]
        assert history[-1]["decision"]["decision"] == "approved"
        assert client.get("/api/requisitions/REQ-001", headers=BUYER).json()["status"] == "closed"


def test_concurrent_submissions_and_rejection(app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    with TestClient(app) as client:
        _, first = make_draft(client, "甲")
        _, second = make_draft(client, "丙")
        barrier = Barrier(2, timeout=5)

        def attempt(draft):
            barrier.wait()
            return draft, submit(client, draft, draft["quote_version_id"])

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(attempt, (first, second)))
        assert sorted(response.status_code for _, response in outcomes) == [200, 409]
        winner, response = next(row for row in outcomes if row[1].status_code == 200)
        assert decide(client, winner, response.json()["submission_id"], "rejected",
                      reason="请复核规格").status_code == 200
        assert submit(client, winner, winner["quote_version_id"]).status_code == 409
        loser = next(draft for draft, result in outcomes if result.status_code == 409)
        assert submit(client, loser, loser["quote_version_id"]).status_code == 200


def test_approval_and_quote_change_race(app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    with TestClient(app) as client:
        quote, draft = make_draft(client, "丙")
        submission = submit(client, draft, draft["quote_version_id"]).json()["submission_id"]
        barrier = Barrier(2, timeout=5)

        def change():
            barrier.wait()
            return client.post(f"/api/quotes/{quote['id']}/versions", headers=BUYER,
                               json=quotation(quote["message_id"], freight=8000))

        def approve():
            barrier.wait()
            return decide(client, draft, submission)

        with ThreadPoolExecutor(2) as pool:
            change_result = pool.submit(change)
            approval_result = pool.submit(approve)
            change_status = change_result.result().status_code
            approval_status = approval_result.result().status_code
        detail = client.get(f"/api/drafts/{draft['id']}", headers=APPROVER).json()
        assert detail["submissions"][0]["snapshot"]["total"] == 87500
        if change_status == 201:
            assert (approval_status, detail["status"]) == (409, "needs_recheck")
            assert detail["submissions"][0]["decision"] is None
        else:
            assert (change_status, approval_status, detail["status"]) == (409, 200, "approved")


def test_workspace_can_rediscover_existing_drafts_and_quote_versions(app):
    with TestClient(app) as client:
        quote, draft = make_draft(client, "丙")
        submitted = submit(client, draft, draft["quote_version_id"]).json()
        proposed = save(client, quote, quotation(quote["message_id"], freight=5000, confirmed=False))
        base = "/api/requisitions/REQ-001"
        evaluation = client.get(base + "/evaluations", headers=BUYER).json()[0]
        assert evaluation["version_id"] == proposed["version_id"]
        assert evaluation["latest_confirmed_version_id"] == draft["quote_version_id"]
        assert evaluation["confirmed_evaluation"]["total"] == 87500
        assert evaluation["confirmed_evaluation"]["status"] == "feasible"
        listing = client.get(base + "/drafts", headers=APPROVER)
        assert listing.status_code == 200
        assert listing.json() == [{
            "id": draft["id"], "quote_id": quote["id"], "vendor": "丙", "status": "pending",
            "quote_version_id": draft["quote_version_id"], "submission_id": submitted["submission_id"],
        }]
