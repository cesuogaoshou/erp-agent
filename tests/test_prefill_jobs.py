from concurrent.futures import ThreadPoolExecutor
from time import time

from fastapi.testclient import TestClient

from backend.storage import database
from test_quotes import APPROVER, BUYER, app, create_quote, quotation, save


def fake_model(lines, messages, _method):
    from backend.prefill import suggest
    return suggest(lines, messages, "rule")


def queue(client, quote_id):
    response = client.post(f"/api/quotes/{quote_id}/prefill-jobs", headers=BUYER, json={})
    assert response.is_success, response.text
    return response.json()["job"]


def latest(client, quote_id):
    return client.get(f"/api/quotes/{quote_id}/prefill-jobs", headers=BUYER).json()["job"]


def details(client, quote_id, job_id):
    response = client.get(f"/api/quotes/{quote_id}/prefill-jobs/{job_id}", headers=BUYER)
    assert response.is_success, response.text
    return response.json()["job"]


def test_job_is_durable_reviewed_explicitly_and_stale_results_cannot_save(app, tmp_path, monkeypatch):
    from backend.prefill_jobs import run_once

    engine = database(f"sqlite:///{(tmp_path / 'campus.db').as_posix()}")
    monkeypatch.setattr("backend.prefill_jobs.suggest", fake_model)
    try:
        with TestClient(app) as client:
            quote = create_quote(client, "后台任务商家")
            quote_id = quote["id"]
            original = quotation(quote["message_id"], freight=3500)
            version = save(client, quote, original)
            assert latest(client, quote_id) is None
            assert client.post(f"/api/quotes/{quote_id}/prefill-jobs", headers=APPROVER, json={}).status_code == 403
            with ThreadPoolExecutor(2) as pool:
                jobs = list(pool.map(lambda _: queue(client, quote_id), range(2)))
            job_id = jobs[0]["id"]
            assert jobs[1]["id"] == job_id
            assert latest(client, quote_id)["status"] == "queued"

        assert run_once(engine)
        with TestClient(app) as client:
            ready = details(client, quote_id, job_id)
            assert ready["status"] == "succeeded"
            assert ready["result"]["baseline_version_id"] == version["version_id"]
            rows = client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).json()
            assert rows[0]["version_id"] == version["version_id"]
            update = client.post(f"/api/quotes/{quote_id}/messages", headers=BUYER, json={"message": "运费变更为40元。"})
            assert update.is_success
            stale = details(client, quote_id, job_id)
            assert stale["status"] == "stale" and not stale.get("result")
            response = client.post(f"/api/quotes/{quote_id}/versions", headers=BUYER, json={
                **original, "prefill_job_id": job_id,
            })
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "prefill_job_stale"
            assert queue(client, quote_id)["id"] != job_id
            assert run_once(engine)
            current_id = latest(client, quote_id)["id"]
            assert details(client, quote_id, current_id)["status"] == "succeeded"
            response = client.post(f"/api/quotes/{quote_id}/versions", headers=BUYER, json={
                **original, "prefill_job_id": current_id,
            })
            assert response.is_success, response.text
    finally:
        engine.dispose()


def test_failed_prefill_can_be_retried_explicitly(app, tmp_path, monkeypatch):
    from backend.prefill import ModelUnavailable
    from backend.prefill_jobs import run_once

    def unavailable(*_):
        raise ModelUnavailable("模拟模型超时")

    engine = database(f"sqlite:///{(tmp_path / 'campus.db').as_posix()}")
    try:
        with TestClient(app) as client:
            quote_id = create_quote(client, "重试商家")["id"]
            first = queue(client, quote_id)
            monkeypatch.setattr("backend.prefill_jobs.suggest", unavailable)
            assert run_once(engine)
            failure = details(client, quote_id, first["id"])
            assert failure["status"] == "failed" and failure["error"]
            assert not run_once(engine)
            next_job = queue(client, quote_id)
            assert next_job["id"] != first["id"]
            monkeypatch.setattr("backend.prefill_jobs.suggest", fake_model)
            assert run_once(engine)
            assert latest(client, quote_id)["status"] == "succeeded"
    finally:
        engine.dispose()


def test_expired_lease_fences_old_worker(app, tmp_path):
    from backend.prefill_jobs import claim_job, finish_job

    engine = database(f"sqlite:///{(tmp_path / 'campus.db').as_posix()}")
    try:
        with TestClient(app) as client:
            quote_id = create_quote(client, "租约商家")["id"]
            job_id = queue(client, quote_id)["id"]
            now = int(time()) + 2
            claimed = claim_job(engine, now=now)
            assert claimed and claimed["id"] == job_id
            assert claim_job(engine, now=now) is None
            claimed_again = claim_job(engine, now=now + 3600)
            assert claimed_again and claimed_again["id"] == job_id
            finish_job(engine, claimed, error="旧 worker 迟到")
            assert latest(client, quote_id)["status"] == "running"
            finish_job(engine, claimed_again, error="新 worker 执行失败")
            job = latest(client, quote_id)
            assert job["status"] == "failed" and job["error"] == "新 worker 执行失败"
    finally:
        engine.dispose()
