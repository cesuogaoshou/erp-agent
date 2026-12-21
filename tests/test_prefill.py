import json
from pathlib import Path

from fastapi.testclient import TestClient

from test_quotes import APPROVER, BUYER, app, create_quote, quotation, save


CASES = json.loads((Path(__file__).parent / "fixtures/quote_extraction.json").read_text(encoding="utf-8"))


def test_rule_closeout_values_and_uncertainty_evidence():
    from scripts.compare_prefill_closeout import score

    cases = json.loads((Path(__file__).parent / "fixtures/quote_extraction_closeout.json").read_text(encoding="utf-8"))
    for case in cases:
        result = score("rule", 1, case)
        assert result["errors"] == {}, case["id"]
        assert all(
            cell["status"] == "needs_confirmation" and cell["from_expected_message"]
            for cell in result["review_evidence"].values()
        ), case["id"]


def test_mixed_item_price_revision_does_not_reuse_old_price():
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    change = "袋子按证件到货时间一起送，袋子每个再便宜五毛，证件照旧。"
    result = suggest(LINES, [
        {"id": 1, "text": "定制帆布袋：10元/个，可供60个。\n参赛证：3元/张。"},
        {"id": 2, "text": change},
    ], "rule")
    bag, badge = (result["suggestion"]["lines"][key] for key in ("BAG", "BADGE"))
    assert bag["unit_price"] is None and bag["available_quantity"] == 60
    assert badge["unit_price"] == 300
    assert result["evidence_messages"]["BAG.unit_price"] == 2


def test_quote_guard_filters_buyer_turn_and_preserves_supplier_turn(monkeypatch):
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    buyer = "采购方问：参赛证目标2026-12-18 13:30到货。"
    supplier = "供应商：参赛证2.20元/张，按张卖。"

    def model(_lines, messages):
        assert buyer not in messages[0]["text"] and supplier in messages[0]["text"]
        return {"lines": {"BADGE": {
            "arrival_at": {"value": "2026-12-18T13:30:00+08:00", "message_id": 1, "excerpt": buyer},
            "unit_price": {"value": 220, "message_id": 1, "excerpt": supplier},
        }}}

    monkeypatch.setattr("backend.prefill.call_model", model)
    for method in ("rule", "model"):
        badge = suggest(LINES, [{"id": 1, "text": buyer + "\n" + supplier}], method)["suggestion"]["lines"]["BADGE"]
        assert badge["arrival_at"] is None
        assert badge["unit_price"] == 220


def test_quote_guard_clears_withdrawn_stock_but_accepts_later_reconfirmation(monkeypatch):
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    old = "参赛证：可供76张，2元/张。"
    withdrawal = "供应商：参赛证之前报的可供量撤回，库存尚未盘清。"
    new = "供应商：参赛证可供65张。"

    def model(_lines, messages):
        source = messages[-1] if len(messages) == 3 else messages[0]
        return {"lines": {"BADGE": {"available_quantity": {
            "value": 65 if len(messages) == 3 else 76, "message_id": source["id"], "excerpt": source["text"]
        }, "unit_price": {"value": 200, "message_id": messages[0]["id"], "excerpt": old}}}}

    monkeypatch.setattr("backend.prefill.call_model", model)
    messages = [{"id": 5, "text": old}, {"id": 6, "text": withdrawal}]
    for method in ("rule", "model"):
        result = suggest(LINES, messages, method)
        assert result["suggestion"]["lines"]["BADGE"]["available_quantity"] is None
        assert result["suggestion"]["lines"]["BADGE"]["unit_price"] == 200
        assert result["evidence_messages"]["BADGE.available_quantity"] == 6
        reopened = suggest(LINES, [*messages, {"id": 7, "text": new}], method)
        assert reopened["suggestion"]["lines"]["BADGE"]["available_quantity"] == 65


def test_explicit_standalone_withdrawal_allows_fallback_for_retained_terms(monkeypatch):
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    monkeypatch.setattr("backend.prefill.call_model", lambda *_: {})
    earlier = {"id": 1, "text": "参赛证：可供82张，2.75元/张。运费32元。"}
    result = suggest(LINES, [earlier, {
        "id": 2, "text": "供应商：参赛证的可供量作废，其他条款继续有效。",
    }], "model")
    badge = result["suggestion"]["lines"]["BADGE"]
    assert badge["available_quantity"] is None
    assert badge["unit_price"] == 275 and result["suggestion"]["freight"] == 3200
    assert set(result["rule_fallback_fields"]) == {"BADGE.unit_price", "freight"}


def test_model_prefill_guards_packaging_and_recovers_explicit_omissions(monkeypatch):
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    raw = CASES[0]["messages"][0].replace("，按个卖", "")
    monkeypatch.setattr("backend.prefill.call_model", lambda *_: {
        "lines": {"BAG": {"package_multiple": {
            "value": 1, "message_id": 1, "excerpt": "11元/个",
        }, "arrival_at": {
            "value": None, "message_id": 1, "excerpt": "12:00到货",
        }}},
    })
    result = suggest(LINES, [{"id": 1, "text": raw}], "model")
    suggestion = result["suggestion"]
    assert suggestion["lines"]["BAG"]["package_multiple"] is None
    assert suggestion["lines"]["BAG"]["arrival_at"] is None
    assert suggestion["lines"]["BADGE"]["unit_price"] == 300
    assert "BADGE.unit_price" in result["rule_fallback_fields"]


def test_model_prefill_does_not_reuse_rule_values_from_before_correction(monkeypatch):
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    monkeypatch.setattr("backend.prefill.call_model", lambda *_: {})
    result = suggest(LINES, [
        {"id": 1, "text": CASES[0]["messages"][0]},
        {"id": 2, "text": "袋子改价，参赛证交期还得问，运费稍后答复。"},
    ], "model")
    assert result["suggestion"]["lines"]["BAG"]["unit_price"] is None
    assert result["suggestion"]["lines"]["BADGE"]["arrival_at"] is None
    assert result["suggestion"]["freight"] is None


def test_packaging_requires_matching_quantity_and_sale_terms():
    from backend.prefill import packaging_supported

    assert packaging_supported(20, "每包20个，整包卖", "个")
    assert packaging_supported(1, "可按个出售", "个")
    assert not packaging_supported(1, "不支持散卖", "个")
    assert not packaging_supported(20, "20个一包，另有人说50个一包", "个")
    assert not packaging_supported(50, "每包20个", "个")


def test_prefill_compares_against_reviewed_version_without_mutating_quote(app, monkeypatch):
    def model(lines, messages):
        source = messages[-1]
        def cell(value, excerpt):
            return {"value": value, "message_id": source["id"], "excerpt": excerpt}
        return {"lines": {"BAG": {"unit_price": cell(1050, "袋子改为10.50元一个"),
                                  "arrival_at": cell(None, "到货时间取消")}}}

    monkeypatch.setattr("backend.prefill.call_model", model)
    with TestClient(app) as client:
        quote = create_quote(client, "变更商家")
        old = save(client, quote, quotation(quote["message_id"], freight=3500))
        save(client, quote, quotation(quote["message_id"], freight=6000, confirmed=False))
        client.post(f"/api/quotes/{quote['id']}/messages", headers=BUYER,
                    json={"message": "袋子改为10.50元一个，到货时间取消"}).raise_for_status()
        response = client.post(f"/api/quotes/{quote['id']}/prefill", headers=BUYER,
                               json={"method": "model"})
        response.raise_for_status()
        result = response.json()
        assert result["baseline_version_id"] == old["version_id"]
        fields = {row["field"]: row for row in result["changes"]}
        assert fields["BAG.unit_price"]["status"] == "changed"
        assert fields["BAG.unit_price"]["previous"] == 1100
        assert fields["BAG.unit_price"]["suggested"] == 1050
        assert fields["BAG.arrival_at"]["status"] == "needs_confirmation"
        assert fields["BAG.arrival_at"]["excerpt"] == "到货时间取消"
        assert fields["BAG.arrival_at"]["message_id"] != quote["message_id"]
        assert fields["freight"]["previous"] == 3500
        assert fields["freight"]["suggested"] is None
        rows = client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).json()
        assert rows[0]["confirmed_evaluation"]["total"] == 87500


def test_rule_partial_updates_keep_other_fields_and_original_sources():
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    messages = [
        {"id": 1, "text": CASES[0]["messages"][0]},
        {"id": 2, "text": "运费维持。\n定制帆布袋：取消到货承诺。"},
        {"id": 3, "text": "参赛证：单价改为2.80元/张。"},
    ]
    result = suggest(LINES, messages, "rule")["suggestion"]
    bag, badge = (result["lines"][key] for key in ("BAG", "BADGE"))
    assert result["freight"] == 3500 and result["freight_source"] == 1
    assert bag["available_quantity"] == 60 and bag["sources"]["available_quantity"] == 1
    assert bag["arrival_at"] is None and "arrival_at" not in bag["sources"]
    assert badge["unit_price"] == 280 and badge["sources"]["unit_price"] == 3
    assert badge["package_multiple"] == 1 and badge["sources"]["package_multiple"] == 1


def test_rule_explicit_uncertainty_clears_only_affected_fields():
    from backend.benchmark_prefill import LINES
    from backend.prefill import suggest

    review = suggest(LINES, [
        {"id": 1, "text": CASES[0]["messages"][0]},
        {"id": 2, "text": "运费待确认。\n参赛证：单价待确认，2026-12-18 12:00到货或2026-12-19 12:00到货。"},
    ], "rule")
    result = review["suggestion"]
    assert result["freight"] is None
    badge = result["lines"]["BADGE"]
    assert badge["unit_price"] is None and badge["arrival_at"] is None
    assert badge["available_quantity"] == 60
    assert review["evidence"]["freight"] == "运费待确认。"
    assert "单价待确认" in review["evidence"]["BADGE.unit_price"]
    assert "或" in review["evidence"]["BADGE.arrival_at"]
    assert "unit_price" not in badge["sources"]


def test_rule_prefill_does_not_confirm_or_save(app):
    with TestClient(app) as client:
        quote = create_quote(client, "规则商家")
        client.post(f"/api/quotes/{quote['id']}/messages", headers=BUYER,
                    json={"message": CASES[0]["messages"][0]}).raise_for_status()
        path = f"/api/quotes/{quote['id']}/prefill"
        assert client.post(path, headers=APPROVER, json={"method": "rule"}).status_code == 403
        result = client.post(path, headers=BUYER, json={"method": "rule"}).json()["suggestion"]
        assert result["freight"] == 3500
        assert result["lines"]["BAG"]["unit_price"] == 1100
        assert result["confirmed"] is False
        rows = client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).json()
        assert rows[0]["version_id"] is None


def test_model_requires_verbatim_evidence_and_ignores_confirmation(app, monkeypatch):
    def fake_model(lines, messages):
        return {
            "confirmed": True,
            "lines": {"BAG": {"unit_price": {"value": 1100, "message_id": messages[0]["id"],
                                             "excerpt": "原始报价"},
                              "package_multiple": {"value": 1, "message_id": messages[0]["id"],
                                                   "excerpt": "编造内容"}}},
        }

    monkeypatch.setattr("backend.prefill.call_model", fake_model)
    with TestClient(app) as client:
        quote = create_quote(client, "模型商家")
        result = client.post(f"/api/quotes/{quote['id']}/prefill", headers=BUYER,
                             json={"method": "model"}).json()
        assert result["suggestion"]["lines"]["BAG"]["unit_price"] == 1100
        assert result["suggestion"]["lines"]["BAG"]["package_multiple"] is None
        assert result["suggestion"]["confirmed"] is False
        assert result["evidence"]["BAG.unit_price"] == "原始报价"


def test_missing_model_configuration_keeps_manual_workflow_available(app, monkeypatch):
    for name in ("ERP_MODEL_URL", "ERP_MODEL_NAME", "ERP_MODEL_KEY", "OPENAI_BASE_URL",
                 "OPENAI_MODEL_USER", "OPENAI_MODEL", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with TestClient(app) as client:
        quote = create_quote(client, "待核对商家")
        response = client.post(f"/api/quotes/{quote['id']}/prefill", headers=BUYER,
                               json={"method": "model"})
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "model_unavailable"
        assert client.get("/api/requisitions/REQ-001/evaluations", headers=BUYER).status_code == 200


def test_shared_credentials_are_used_only_with_shared_endpoint(monkeypatch):
    from backend.prefill import call_model
    import httpx

    for name, value in {
        "OPENAI_BASE_URL": "https://old.example/v1/",
        "OPENAI_MODEL": "default",
        "OPENAI_MODEL_USER": "preferred",
        "OPENAI_API_KEY": "shared-test-key",
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("ERP_MODEL_URL", "ERP_MODEL_NAME", "ERP_MODEL_KEY"):
        monkeypatch.delenv(name, raising=False)

    calls = []
    def post(url, *, headers, timeout, json):
        calls.append((url, headers, json["model"]))
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr("backend.prefill.httpx.post", post)
    call_model([], [])
    monkeypatch.setenv("ERP_MODEL_URL", "https://new.example/v1/chat/completions")
    monkeypatch.setenv("ERP_MODEL_NAME", "local")
    call_model([], [])
    assert calls == [
        ("https://old.example/v1/chat/completions", {"Authorization": "Bearer shared-test-key"}, "preferred"),
        ("https://new.example/v1/chat/completions", {}, "local"),
    ]
