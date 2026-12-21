from fastapi.testclient import TestClient
import pytest

from test_quotes import BUYER, app, create_quote

PATH = "/api/requisitions/REQ-001/delivery-impact"


def test_extract_rule_split_and_shipping(app):
    text = "定制帆布袋：20个，2026-12-18 12:00发货；40个，2026-12-19 12:00到校。参赛证照旧。"
    with TestClient(app) as client:
        response = client.post(f"{PATH}/extract", headers=BUYER, json={"text": text, "method": "rule"})
    assert response.status_code == 200, response.text
    bags, badges = response.json()["lines"]
    assert bags["status"] == "proposed"
    assert [(b["quantity"], b["arrival_at"]) for b in bags["batches"]] == [
        (20, None), (40, "2026-12-19T12:00:00+08:00"),
    ]
    assert all(batch["evidence"] in text for batch in bags["batches"])
    assert badges["status"] == "unchanged"


def test_extract_model_rejects_wrong_line_and_fabricated_arrival(app, monkeypatch):
    from backend import delivery_extraction

    text = "袋子十五个，2026-12-18 11:00发货。"
    monkeypatch.setattr(delivery_extraction, "call_json_model", lambda *_: {"lines": [
        {"line_id": "BAG", "status": "proposed", "evidence": text,
         "batches": [{"quantity": 15, "arrival_at": "2026-12-18T11:00:00+08:00", "evidence": text}]},
        {"line_id": "BADGE", "status": "proposed", "evidence": text,
         "batches": [{"quantity": 15, "arrival_at": None, "evidence": text}]},
    ]})
    with TestClient(app) as client:
        response = client.post(f"{PATH}/extract", headers=BUYER, json={"text": text, "method": "model"})
    assert response.status_code == 200
    bags, badges = response.json()["lines"]
    assert bags["batches"][0]["arrival_at"] is None
    assert badges["status"] == "needs_confirmation" and badges["batches"] == []


@pytest.mark.parametrize("text", [
    "定制帆布袋：60个，2026-12-18 12:00到校。更正：推迟到周六。",
    "定制帆布袋：60个，2026-12-16 16:00到校。实际到校时间是2026-12-19 16:00。",
    "定制帆布袋：60个，赶不上2026-12-18 12:00到校。",
    "定制帆布袋：60个，原定2026-12-18 12:00到校，本周做不出来。",
    "定制帆布袋：每箱20个，2箱，2026-12-18 12:00到校。",
    "定制帆布袋：打样2个，量产2026-12-18 12:00到校。",
    "定制帆布袋：最多20个，2026-12-18 12:00到校。",
    "定制帆布袋：20个左右，2026-12-18 12:00到校。",
    "定制帆布袋：60个，2026-12-18 12:00到校；补充：只有20个能按时，余下周六到。",
    "定制帆布袋：60个，2026-12-18 12:00到校；补充：只有20个，到校没问题。",
    "定制帆布袋：60个，2026-12-18 12:00到校，" + "说明" * 500,
    "定制帆布袋：数量不变，交期改到周六。",
    "定制帆布袋：需要60个，2026-12-18 12:00前到校。",
    "定制帆布袋：60个，2026-12-18 12:00到校；剩下数量还没确定。",
    "定制帆布袋：首批20个，2026-12-18 12:00到校。",
    "定制帆布袋：60个，2026-12-18 12:00到校，剩下的等通知。",
])
def test_rule_rejects_unclear_correction(text):
    from backend.delivery_extraction import extract_delivery

    result = extract_delivery([{"id": "BAG", "name": "定制帆布袋", "unit": "个"}], text, "rule")
    assert result["lines"][0]["status"] == "needs_confirmation"


def test_model_omission_uses_only_explicit_named_rule_result(monkeypatch):
    from backend import delivery_extraction

    lines = [{"id": "BAG", "name": "定制帆布袋", "unit": "个"}]
    text = "定制帆布袋：60个，2026-12-18 12:00到校。"
    monkeypatch.setattr(delivery_extraction, "call_json_model", lambda *_: {"lines": []})
    assert delivery_extraction.extract_delivery(lines, text, "model")["lines"][0]["status"] == "proposed"
    monkeypatch.setattr(delivery_extraction, "call_json_model", lambda *_: {
        "lines": [{"line_id": "BAG", "status": "needs_confirmation", "batches": []}],
    })
    assert delivery_extraction.extract_delivery(lines, text, "model")["lines"][0]["status"] == "needs_confirmation"


def test_rule_keeps_non_exact_arrival_time_unconfirmed():
    from backend.delivery_extraction import extract_delivery

    lines = [{"id": "BAG", "name": "定制帆布袋", "unit": "个"}]
    text = "定制帆布袋：60个，2026-12-18 12:00前到校。"
    result = extract_delivery(lines, text, "rule")["lines"][0]
    assert result["status"] == "proposed"
    assert result["batches"][0].quantity == 60
    assert result["batches"][0].arrival_at is None


def test_rule_endpoint_handles_aliases_and_rechecks_partial_correction(app, monkeypatch):
    from backend import delivery_extraction

    def unexpected_model_call(*_):
        pytest.fail("Rule extraction must work without a model")

    monkeypatch.setattr(delivery_extraction, "call_json_model", unexpected_model_call)
    text = "袋子六十个，2026-12-18 12:00到校。参赛证照旧。"
    with TestClient(app) as client:
        def extract(source):
            response = client.post(f"{PATH}/extract", headers=BUYER, json={"text": source, "method": "rule"})
            assert response.status_code == 200
            return response.json()["lines"]

        bags, badges = extract(text)
        assert bags["status"] == "proposed" and bags["batches"][0]["quantity"] == 60
        assert badges["status"] == "unchanged"
        bags, badges = extract(text + "补一句，袋子只能先到25个，别的现在说不准。")
        assert bags["status"] == "needs_confirmation" and bags["batches"] == []
        assert badges["status"] == "unchanged"


@pytest.mark.parametrize(("scenario", "available", "gap", "pending", "expected_reason"), [
    ("baseline", 40, 20, 0, "included"),
    ("late", 30, 30, 0, "late_arrival"),
    ("duplicate", 40, 20, 0, "duplicate_batch"),
    ("dispatch_only", 30, 30, 10, "arrival_unknown"),
])
def test_delivery_impact_scenarios(app, scenario, available, gap, pending, expected_reason):
    with TestClient(app) as client:
        response = client.get(f"{PATH}/scenarios", headers=BUYER)
        assert response.status_code == 200
        commitments = response.json()["commitments"]
        response = client.post(PATH, headers=BUYER, json={
            "scenario": scenario, "commitments": commitments,
        })
        assert response.status_code == 200, response.text
        bags, badges = response.json()["lines"]
        assert (bags["available"], bags["shortage"], bags["pending"]) == (available, gap, pending)
        assert bags["shortage_if_pending_arrives"] == gap - pending
        assert expected_reason in {item["reason"] for item in bags["sources"]}
        assert badges["shortage"] == 0


def test_delivery_impact_is_read_only_and_counts_exact_deadline(app):
    with TestClient(app) as client:
        create_quote(client, "已有报价")
        quotes = "/api/requisitions/REQ-001/evaluations"
        before = client.get(quotes, headers=BUYER).json()
        commitments = client.get(f"{PATH}/scenarios", headers=BUYER).json()["commitments"]
        commitments[0]["arrival_at"] = "2026-12-18T17:00:00+08:00"
        data = {"scenario": "baseline", "commitments": commitments}
        assert client.post(PATH, json=data).status_code == 401
        result = client.post(PATH, headers=BUYER, json=data)
        assert result.status_code == 200
        assert result.json()["lines"][0]["available"] == 40
        assert client.get(quotes, headers=BUYER).json() == before
        data["scenario"] = "duplicate"
        conflict = client.post(PATH, headers=BUYER, json=data)
        assert conflict.status_code == 422
        assert conflict.json()["detail"]["code"] == "conflicting_batch"


def test_mismatched_specification_is_excluded_even_if_on_time(app):
    with TestClient(app) as client:
        commitments = client.get(f"{PATH}/scenarios", headers=BUYER).json()["commitments"]
        commitments[0]["matches_spec"] = False
        result = client.post(PATH, headers=BUYER, json={"scenario": "baseline", "commitments": commitments})
        assert result.status_code == 200
        bags = result.json()["lines"][0]
        assert bags["shortage"] == 40
        assert bags["sources"][1]["reason"] == "spec_mismatch"
