from unittest.mock import Mock

from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError

from backend.prefill_limit import PrefillLimit
from test_quotes import BUYER, app, create_quote


def test_shared_admission_responses_and_existing_job_reuse(monkeypatch, app, tmp_path):
    from backend.main import create_app

    limiter = PrefillLimit("redis://127.0.0.1:1", 1, 60)
    limiter.client = Mock()
    limiter.client.eval.side_effect = [0, 45, ConnectionError("offline")]
    monkeypatch.setattr(PrefillLimit, "from_environment", lambda: limiter)
    url = f"sqlite:///{(tmp_path / 'campus.db').as_posix()}"
    with TestClient(create_app(url)) as first, TestClient(create_app(url)) as second:
        a = create_quote(first, "报价一")["id"]
        b = create_quote(second, "报价二")["id"]
        path = f"/api/quotes/{a}/prefill-jobs"
        created = first.post(path, headers=BUYER, json={})
        assert created.status_code == 202
        assert second.post(path, headers=BUYER, json={}).json() == created.json()
        denied = second.post(f"/api/quotes/{b}/prefill-jobs", headers=BUYER, json={})
        assert denied.status_code == 429 and denied.headers["Retry-After"] == "45"
        offline = first.post(f"/api/quotes/{b}/prefill-jobs", headers=BUYER, json={})
        assert offline.status_code == 503
        assert offline.json()["detail"]["code"] == "prefill_rate_unavailable"
        assert first.get(path, headers=BUYER).json() == created.json()
        assert first.post(f"/api/quotes/{b}/prefill", headers=BUYER, json={"method": "rule"}).is_success
        assert second.post(f"/api/quotes/{b}/prefill", headers=BUYER, json={"method": "model"}).status_code == 409
        impact = "/api/requisitions/REQ-001/delivery-impact/extract"
        assert first.post(impact, headers=BUYER, json={"method": "model", "text": "模拟"}).status_code == 409
        assert first.post(impact, headers=BUYER, json={"method": "rule", "text": "模拟"}).is_success
        assert limiter.client.eval.call_count == 3
