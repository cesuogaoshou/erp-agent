from secrets import token_urlsafe
from time import time

from fastapi.testclient import TestClient

from test_quotes import BUYER, app, quotation


def login(client, username, passwords):
    response = client.post("/api/auth/login", json={"username": username, "password": passwords[username]})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def test_two_activities_and_two_app_instances(app, tmp_path, monkeypatch):
    from backend.accounts import bootstrap
    from backend.main import create_app
    from backend.storage import database

    url = f"sqlite:///{(tmp_path / 'campus.db').as_posix()}"
    passwords = {f"{role}-{team}": token_urlsafe(24)
                 for team in ("a", "b") for role in ("buyer", "approver", "warehouse")}
    engine = database(url)
    try:
        bootstrap(engine, passwords)
    finally:
        engine.dispose()
    monkeypatch.setenv("ERP_AUTH_MODE", "accounts")
    with TestClient(create_app(url)) as first, TestClient(create_app(url)) as second:
        assert first.get("/api/requisitions/REQ-001", headers=BUYER).status_code == 401
        invalid = first.post("/api/auth/login", json={"username": "buyer-a", "password": "invalid"})
        assert invalid.status_code == 401 and "invalid" not in invalid.json()["detail"]["message"]
        oversized = "test-secret-" * 30
        invalid = first.post("/api/auth/login", json={"username": "buyer-a", "password": oversized})
        assert invalid.status_code == 422 and oversized not in invalid.text
        buyer_a, buyer_b = [login(first, name, passwords) for name in ("buyer-a", "buyer-b")]
        approver = login(second, "approver-a", passwords)
        warehouse = login(second, "warehouse-a", passwords)
        req = "/api/requisitions/REQ-001"
        activities = second.get("/api/activities", headers=buyer_a).json()["activities"]
        assert [item["id"] for item in activities] == ["REQ-001"]
        assert second.get("/api/requisitions/REQ-002", headers=buyer_b).status_code == 200
        assert first.get(req, headers=buyer_a).status_code == 200
        for suffix in ("", "/drafts", "/evaluations", "/fulfillment", "/warehouse", "/supplier-exceptions"):
            assert second.get(req + suffix, headers=buyer_b).status_code == 404, suffix
        response = first.post(req + "/quotes", headers=buyer_a, json={"vendor": "甲", "message": "模拟原文"})
        assert response.status_code == 201
        quote = response.json()
        qp = f"/api/quotes/{quote['id']}"
        assert second.get(qp + "/prefill-jobs", headers=buyer_b).status_code == 404
        assert second.post(qp + "/messages", headers=buyer_b, json={"message": "模拟"}).status_code == 404

        response = first.post(qp + "/versions", headers=buyer_a, json=quotation(quote["message_id"], freight=3500))
        assert response.status_code == 201
        version_id = response.json()["version_id"]
        draft = first.post(req + "/drafts", headers=buyer_a, json={
            "quote_id": quote["id"], "quote_version_id": version_id,
        }).json()
        dp = f"/api/drafts/{draft['id']}"
        assert second.get(dp, headers=buyer_b).status_code == 404
        submitted = first.post(dp + "/submit", headers=buyer_a, json={"quote_version_id": version_id})
        assert submitted.status_code == 200
        submission_id = submitted.json()["submission_id"]
        decision = {"decision": "approved", "submission_id": submission_id}
        assert first.post(dp + "/decision", headers=buyer_a, json=decision).status_code == 403
        assert second.post(dp + "/decision", headers=approver, json=decision).status_code == 200
        receipt = {"submission_id": submission_id, "receipt_ref": "R1", "line_id": "BAG", "quantity": 20}
        assert first.post(req + "/fulfillment/receipts", headers=approver, json=receipt).status_code == 403
        assert first.post(req + "/fulfillment/receipts", headers=buyer_a, json=receipt).status_code == 200
        assert second.post(req + "/warehouse/stock-in", headers=warehouse, json={"receipt_ref": "R1"}).status_code == 200
        approver_b = login(second, "approver-b", passwords)
        warehouse_b = login(second, "warehouse-b", passwords)
        second_req = "/api/requisitions/REQ-002"
        response = second.post(second_req + "/quotes", headers=buyer_b, json={"vendor": "乙", "message": "模拟原文"})
        assert response.status_code == 201
        quote_b = response.json()
        response = first.post(f"/api/quotes/{quote_b['id']}/versions", headers=buyer_b,
                              json=quotation(quote_b["message_id"], freight=3500))
        assert response.status_code == 201
        version_b = response.json()["version_id"]
        response = first.post(second_req + "/drafts", headers=buyer_b, json={
            "quote_id": quote_b["id"], "quote_version_id": version_b,
        })
        assert response.status_code == 201
        draft_b = f"/api/drafts/{response.json()['id']}"
        submitted = second.post(draft_b + "/submit", headers=buyer_b, json={"quote_version_id": version_b})
        assert submitted.status_code == 200
        submission_b = submitted.json()["submission_id"]
        decision_b = {"decision": "approved", "submission_id": submission_b}
        assert first.post(draft_b + "/decision", headers=approver, json=decision_b).status_code == 404
        assert first.post(draft_b + "/decision", headers=approver_b, json=decision_b).status_code == 200
        assert second.post(second_req + "/fulfillment/receipts", headers=buyer_b, json={
            **receipt, "submission_id": submission_b,
        }).status_code == 200
        assert first.post(second_req + "/warehouse/stock-in", headers=warehouse_b,
                          json={"receipt_ref": "R1"}).status_code == 200
        assert first.get(second_req + "/warehouse", headers=warehouse).status_code == 404

        assert first.post("/api/auth/logout", headers=buyer_a).is_success
        assert second.get(req, headers=buyer_a).status_code == 401

        from backend.storage import account_sessions

        engine = database(url)
        try:
            with engine.begin() as connection:
                connection.execute(account_sessions.update().where(
                    account_sessions.c.account_id == "buyer-b",
                ).values(expires_at=int(time()) - 1))
            assert first.get(second_req, headers=buyer_b).status_code == 401
        finally:
            engine.dispose()
