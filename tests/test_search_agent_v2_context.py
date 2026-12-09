from agent.app.search_agent_v2 import context_window as ctx
from agent.app.search_agent_v2.presentation import read_answer_input, read_answer_decision
from agent.app.search_agent_v2.contracts import Decision
from agent.app.search_agent_v2.evidence import validate_citations
import pytest


def test_read_scope_keeps_grounded_requests_and_leaves_followup_open():
    state = {"budget_yuan":{"max":2000}, "history":[{"role":"user","content":"关注续航，预算2000元"},
                                                   {"role":"user","content":"显示这几款"}]}
    cards = {"17":{"display_index":3,"title":"手机甲","demo_price_yuan":1999}}
    plan = Decision(action="read_products", tool="local.read_products", product_ids=["17"], read_context="product")
    simple = read_answer_input("介绍第三款", plan, state, cards)
    assert set(simple) == {"user","read_context","evidence"}
    plan.focus_quote = "关注续航"
    scoped = read_answer_input("按刚才的要求介绍第三款", plan, state, cards)
    assert scoped["requirements"]["user_requests"] == ["关注续航，预算2000元"]
    assert scoped["requirements"]["budget_yuan"] == {"max":2000}
    plan.focus_quote = "捏造的要求"
    assert read_answer_input("按前面的要求", plan, state, cards)["requirements"]["user_requests"] == [
        "关注续航，预算2000元", "显示这几款"]
    plan.read_context = "continue"
    assert read_answer_input("介绍第三款，再找一款", plan, state, cards) is None
    with pytest.raises(ValueError):
        read_answer_decision({"action":"answer", "text":"第3款演示价399元", "quotes":["手机甲"]}, cards)
    with pytest.raises(ValueError):
        read_answer_decision({"action":"answer", "text":"超过800元预算", "quotes":["手机甲"]}, cards)
    result = read_answer_decision({"action":"answer", "text":"第3款演示价1999元", "quotes":["手机乙"]}, cards)
    with pytest.raises(ValueError):
        validate_citations(Decision.model_validate(result), cards)


def test_budget_projection_keeps_comparison_evidence_and_original_state(monkeypatch):
    monkeypatch.setattr(ctx, "prompt_size", lambda *_: 100)
    state = {"shown": ["17"], "history": []}
    card = {"id": "17", "title": "翻盖手机", "display_index": 1, "demo_price_yuan": 699,
            "brand": "示例", "categories": ["手机"]}
    payload = {"state": state, "user": "预算改为八百元以内", "evidence": {"17": card}}
    result = ctx.prepare("update_plan", payload)
    assert result["evidence"] == {} and result["state"]["shown"] == []
    assert payload["state"]["shown"] == ["17"] and payload["evidence"]["17"] == card
    payload["user"] += "，第一款符合吗？"
    assert ctx.prepare("update_plan", payload)["evidence"] == payload["evidence"]
    payload["user"] = "第一款多少钱？"
    projection = ctx.prepare("evaluate", payload)["evidence"]["17"]
    assert projection["title"] == card["title"] and projection["demo_price_yuan"] == 699
    assert "categories" not in projection


def test_catalog_followup_preserves_filters_and_keeps_referenced_cards(monkeypatch):
    monkeypatch.setattr(ctx, "prompt_size", lambda *_: 100)
    filters = {"category":"手机","brand":{"include":["华为"]},"budget":{"max_cents":100000}}
    state = {"catalog_source":"local","query":"适合打游戏的华为手机","constraints":filters,"shown":["17"]}
    payload = {"state":state,"user":"帮我看看京东有没有适合拍照的手机","evidence":{"17":{"title":"示例手机"}}}
    prepared = ctx.prepare("update_plan", payload)
    assert prepared["evidence"] == {}
    assert prepared["state"]["constraints"] == filters
    assert payload["state"]["shown"] == ["17"]
    payload["user"] = "京东有没有和第一款同款的？"
    assert ctx.prepare("update_plan", payload)["evidence"] == payload["evidence"]


def test_preference_survives_history_eviction_and_can_be_revoked(monkeypatch):
    monkeypatch.setattr(ctx, "size", lambda value: len(value) * 260)
    state = {"history": []}
    ctx.commit_memory(state, "请推荐手机，大字优先", "已找到手机")
    ctx.commit_memory(state, "第二款多少钱？", "699元")
    view = ctx.history_view(state)
    assert view["history"][0]["content"] == "第二款多少钱？"
    assert view["history_summary"]["compressed_turns"] == 1
    assert view["active_preferences"] == ["大字"]
    products = [{"id": "1", "title": "大屏手机"}, {"id": "2", "title": "大字体手机"}]
    assert [p["id"] for p in ctx.preferred_order(products, view["active_preferences"])] == ["2", "1"]
    ctx.commit_memory(state, "不用大字优先了", "好的")
    assert "active_preferences" not in ctx.history_view(state)
