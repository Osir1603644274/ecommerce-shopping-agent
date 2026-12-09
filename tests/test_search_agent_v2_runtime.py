"""Deterministic orchestration tests; model stubs are used ONLY in these tests."""
import asyncio
import copy
import pytest
from agent.app.search_agent_v2 import runtime
from agent.app.search_agent_v2.core import fresh_state


async def progress(event):
    pass


@pytest.mark.parametrize("current_quote_failure", [False, True])
def test_empty_refilter_reports_only_the_current_quote_failure(monkeypatch, tmp_path, current_quote_failure):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    state = fresh_state()
    state.update(query="华为手机 游戏", constraints={"brand": {"include": ["华为"], "exclude": []}},
                 _recall_pool={"query": "华为手机 游戏", "ids": ["kuaisearch:1"]})

    async def model(self, kind, request):
        assert request["stage"] == "update_plan"
        self.limited_at("commerce_quote")  # Previous-card refresh expired.
        return {"results": [{"output": {
            "update": {"changes": [{"field": "condition", "value": "new", "source_text": "不要二手的"}]},
            "decision": {"action": "search", "tool": "local.search"}}}]}

    async def rank(phases, *args, **kwargs):
        if current_quote_failure:
            phases.limited_at("commerce_service")
        return [], {"counts": {"final": 0}}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "rank_candidates", rank)
    result = asyncio.run(runtime.run_turn(state, "不要二手的", tmp_path, progress))
    assert result["searches"] == 0 and result["tool_calls"] == 1
    assert result["answer_mode"] == ("quote_unavailable" if current_quote_failure else "verified_empty_summary")
    assert result["products"] == [] and result["state"]["shown"] == []


def test_sparse_condition_results_return_without_evaluation(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    state = fresh_state()
    state.update(query="华为手机 游戏", constraints={"brand": {"include": ["华为"], "exclude": []}},
                 _recall_pool={"query": "华为手机 游戏", "ids": ["kuaisearch:1", "kuaisearch:2"]})
    row = {"id": "kuaisearch:1", "title": "华为原封未激活手机", "price_cents": 10000, "match_status": "match"}
    stages = []

    async def model(self, kind, request):
        stages.append(request["stage"])
        assert request["stage"] == "update_plan"
        return {"results": [{"output": {
            "update": {"changes": [{"field": "condition", "value": "new", "source_text": "不要二手的"}]},
            "decision": {"action": "search", "tool": "local.search"}}}]}

    async def rank(phases, query, constraints, ids, replay_id, *, reuse_scores):
        assert constraints["condition"] == "new" and reuse_scores
        return [copy.deepcopy(row)], {"counts": {"final": 1}}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "rank_candidates", rank)
    result = asyncio.run(runtime.run_turn(state, "不要二手的", tmp_path, progress))
    assert stages == ["update_plan"] and result["tool_calls"] == 1
    assert result["answer_mode"] == "cards_only" and result["state"]["shown"] == [row["id"]]


def test_budget_adjustments_refilter_fused_pool_without_recall(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    catalog = {
        f"kuaisearch:{i}": {
            "id": f"kuaisearch:{i}", "title": f"雨伞 {i}", "brand_id": "0", "brand": "",
            "categories": [], "category_ids": [], "price_cents": price,
        }
        for i, price in ((1, 600000), (2, 400000), (3, 900000))
    }
    state = fresh_state()
    state.update(query="雨伞", shown=["kuaisearch:1"], evidence={"kuaisearch:1": catalog["kuaisearch:1"]},
                 _recall_pool={"query": "雨伞", "ids": list(catalog)})
    tools = []

    class FakeCatalog:
        def resolve(self, constraints):
            return {}

        def get(self, ids):
            return [copy.deepcopy(catalog[product_id]) for product_id in ids]

        def close(self):
            pass

    async def enrich(products):
        return copy.deepcopy(products)

    async def model(self, kind, request):
        if kind == "llm":
            text = request["payload"]["user"]
            price = {"五千元以下的": 500000, "七千元以下的": 700000}[text]
            return {"results": [{"output": {
                "update": {"query": "雨伞", "changes": [
                    {"field": "budget", "value": {"max_cents": price}, "source_text": text},
                ]},
                "decision": {"action": "search", "tool": "local.search"},
            }}]}
        tool = request["tool"]
        assert tool in {"colbert", "ce"} and request["reuse_scores"]
        tools.append((tool, [p["id"] for p in request["products"]]))
        return {"scores": [1.0] * len(request["products"]), "model": tool}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "Catalog", FakeCatalog)
    monkeypatch.setattr(runtime, "enrich", enrich)
    first = asyncio.run(runtime.run_turn(state, "五千元以下的", tmp_path / "tighten", progress))
    second = asyncio.run(runtime.run_turn(first["state"], "七千元以下的", tmp_path / "relax", progress))

    assert first["state"]["shown"] == ["kuaisearch:2"]
    assert second["state"]["shown"] == ["kuaisearch:1", "kuaisearch:2"]
    for result in (first, second):
        assert result["searches"] == 0 and result["trace"] == [] and result["tool_calls"] == 1
        assert result["candidate_reuse"] == {"query": "雨伞", "count": 3}
        assert result["state"]["_recall_pool"] == state["_recall_pool"]
    assert tools == [
        ("colbert", ["kuaisearch:2"]), ("ce", ["kuaisearch:2"]),
        ("colbert", ["kuaisearch:1", "kuaisearch:2"]), ("ce", ["kuaisearch:1", "kuaisearch:2"]),
    ]


def test_new_umbrella_style_searches_with_model_supplied_query(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    state = fresh_state()
    state.update(query="雨伞", shown=["kuaisearch:1"], constraints={"budget": {"max_cents": 500000}},
                 _recall_pool={"query": "雨伞", "ids": ["kuaisearch:1"]})
    searches = []

    async def model(self, kind, request):
        assert kind == "llm" and request["stage"] == "update_plan"
        return {"results": [{"output": {
            "update": {"query": "折叠伞", "changes": []},
            "decision": {"action": "search", "tool": "local.search"},
        }}]}

    async def search(phases, query, constraints, prior_ids, replay_id):
        searches.append((query, constraints, prior_ids))
        row = {"id": "kuaisearch:2", "title": "折叠伞", "price_cents": 1000, "match_status": "match"}
        return [row], [row["id"]], {"query": query, "counts": {}, "rrf_and_addback": [row["id"]]}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "search", search)
    result = asyncio.run(runtime.run_turn(state, "我比较喜欢折叠伞。", tmp_path, progress))

    assert searches == [("折叠伞", {"budget": {"max_cents": 500000}}, [])]
    assert result["searches"] == 1 and result["candidate_reuse"] is None
    assert result["state"]["shown"] == ["kuaisearch:2"]
    assert result["state"]["_recall_pool"] == {"query": "折叠伞", "ids": ["kuaisearch:2"]}


def test_recorded_invalid_budget_is_rejected_and_model_repairs_goal_switch(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    old_product = {"id": "kuaisearch:1", "title": "苹果手机", "price_cents": 290000}
    state = fresh_state()
    state.update(query="苹果手机", shown=[old_product["id"]], references=[old_product["id"]],
                 evidence={old_product["id"]: old_product}, constraints={
                     "category": "手机", "brand": {"include": ["苹果"], "exclude": []},
                     "budget": {"max_cents": 300000},
                 })
    text = "算了，我要看无糖可乐，888ml的"
    phases, searches = [], []

    async def model(self, kind, request):
        assert kind == "llm"
        phases.append(request)
        assert request["stage"] == "update_plan"
        if len(phases) == 2:
            assert "validation_error" in request["payload"]
            return {"results": [{"output": {
                "update": {"query": "无糖可乐 888ml", "new_topic": True, "changes": [
                    {"field": "category", "value": "饮料", "source_text": text}]},
                "decision": {"action": "search", "tool": "local.search"}}}]}
        return {"results": [{"output": {
            "update": {"query": "无糖可乐", "changes": [
                {"field": "category", "value": "饮料", "source_text": text},
                {"field": "budget", "value": {"target_cents": 88800}, "source_text": text},
            ]},
            "decision": {"action": "clarify", "text": "是否需要切换为饮料？"},
        }}]}

    async def search(phases, query, constraints, prior_ids, replay_id):
        searches.append((query, constraints, prior_ids))
        product = {"id": "kuaisearch:2", "title": "无糖可乐 888ml", "price_cents": 1000, "match_status": "match"}
        return [product], [], {"counts": {}, "query": query}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    async def unexpected_refresh(products):
        pytest.fail("new product search must not request quotes for previous products")
    monkeypatch.setattr(runtime, "enrich", unexpected_refresh)
    monkeypatch.setattr(runtime, "search", search)
    result = asyncio.run(runtime.run_turn(state, text, tmp_path, progress))

    assert len(phases) == 2 and "explicit_amounts_cents" not in phases[0]["payload"]
    assert searches == [("无糖可乐 888ml", {"category": "饮料"}, [])]
    assert result["state"]["shown"] == ["kuaisearch:2"]
    assert result["state"]["references"] == []
    assert result["answer_mode"] == "cards_only" and result["decision"]["text"] == ""


@pytest.mark.parametrize(("reply", "expected_model"), [
    ("15 Pro", "iPhone 15 Pro"),
    ("苹果十三手机壳", "iPhone 13"),
    ("十三", "iPhone 13"),
    ("苹果十三 Pro Max 手机壳", "iPhone 13 Pro Max"),
])
def test_apple_case_clarifies_then_searches_with_the_replied_model(monkeypatch, tmp_path, reply, expected_model):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    searches = []

    async def model(self, kind, request):
        assert kind == "llm" and request["stage"] == "update_plan"
        payload = request["payload"]
        text = payload["user"]
        assert "explicit_amounts_cents" not in payload
        if text == "苹果手机壳推荐":
            update = {"query": "苹果手机壳", "changes": [
                {"field": "category", "value": "手机壳", "source_text": text},
                {"field": "compatibility", "value": {"brand": "苹果"}, "source_text": text}]}
            decision = {"action": "clarify", "text": "你用的是哪一款 iPhone？"}
        else:
            assert text == reply and payload["state"]["constraints"]["compatibility"] == {"brand": "苹果"}
            update = {"query": f"{expected_model} 手机壳", "changes": [
                {"field": "compatibility", "value": {"model": expected_model}, "source_text": text}]}
            decision = {"action": "search", "tool": "local.search"}
        return {"results": [{"output": {"update": update, "decision": decision}}]}

    async def search(phases, query, constraints, prior_ids, replay_id):
        searches.append((query, constraints))
        product = {"id": "kuaisearch:2", "title": query, "price_cents": 1000, "match_status": "match"}
        return [product], [], {"counts": {}, "query": query}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "search", search)
    first = asyncio.run(runtime.run_turn(fresh_state(), "苹果手机壳推荐", tmp_path / "first", progress))
    assert first["decision"]["action"] == "clarify" and "哪一款 iPhone" in first["decision"]["text"]
    assert first["state"]["constraints"] == {"category": "手机壳", "compatibility": {"brand": "苹果"}}
    assert first["searches"] == 0 and not searches
    assert first["state"]["pending_clarification"] == "compatibility.model"

    second = asyncio.run(runtime.run_turn(first["state"], reply, tmp_path / "second", progress))
    assert second["searches"] == 1
    assert "pending_clarification" not in second["state"]
    assert searches == [(f"{expected_model} 手机壳", {
        "category": "手机壳", "compatibility": {"brand": "苹果", "model": expected_model},
    })]


def test_missing_case_model_remains_pending_until_model_or_broad_browsing(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    state = fresh_state()
    state.update(query="苹果手机壳", constraints={"category": "手机壳", "compatibility": {"brand": "苹果"}},
                 pending_clarification="compatibility.model")
    searches = []

    async def model(self, kind, request):
        text = request["payload"]["user"]
        changes = []
        if "20元" in text:
            changes = [{"field": "budget", "value": {"max_cents": 2000}, "source_text": text}]
        return {"results": [{"output": {
            "update": {"query": "苹果透明手机壳", "changes": changes},
            "decision": {"action": "clarify", "text": "请问手机型号？"} if changes else {"action": "search", "tool": "local.search"},
        }}]}

    async def search(phases, query, constraints, prior_ids, replay_id):
        searches.append((query, constraints))
        return [{"id": "kuaisearch:2", "title": query, "price_cents": 1000, "match_status": "match"}], [], {"counts": {}}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "search", search)
    first = asyncio.run(runtime.run_turn(state, "预算20元以内，透明的", tmp_path / "first", progress))
    assert first["decision"]["action"] == "clarify" and not searches
    assert first["state"]["constraints"]["budget"] == {"max_cents": 2000}
    second = asyncio.run(runtime.run_turn(first["state"], "先看看通用款", tmp_path / "second", progress))
    assert second["searches"] == 1 and len(searches) == 1
    assert "pending_clarification" not in second["state"]


@pytest.mark.parametrize(("text", "query", "category", "expected_compatibility"), [
    ("倍思的 iPhone 15 Pro 手机壳，30元以内", "倍思 iPhone 15 Pro 手机壳", "手机壳", {"brand": "苹果", "model": "iPhone 15 Pro"}),
    ("苹果手机壳先看看通用款", "苹果手机壳", "手机壳", {"brand": "苹果"}),
    ("苹果手机推荐", "苹果手机", "手机", None),
])
def test_known_case_model_universal_browsing_and_phone_can_search(
    monkeypatch, tmp_path, text, query, category, expected_compatibility,
):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setenv("SEARCH_AGENT_V2_FAST_LISTING", "true")
    searches = []

    async def model(self, kind, request):
        assert kind == "llm" and request["stage"] == "update_plan"
        changes = [{"field": "category", "value": category, "source_text": text}]
        if expected_compatibility:
            changes.append({"field": "compatibility", "value": expected_compatibility, "source_text": text})
        if "倍思" in text:
            assert "explicit_amounts_cents" not in request["payload"]
            changes.extend([
                {"field": "brand", "value": {"include": ["倍思"]}, "source_text": text},
                {"field": "budget", "value": {"max_cents": 3000}, "source_text": text},
            ])
        return {"results": [{"output": {"update": {"query": query, "changes": changes}, "decision": {"action": "search", "tool": "local.search"}}}]}

    async def search(phases, actual_query, constraints, prior_ids, replay_id):
        searches.append(actual_query)
        return [{"id": "kuaisearch:2", "title": actual_query, "price_cents": 1000, "match_status": "match"}], [], {"counts": {}}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "search", search)
    result = asyncio.run(runtime.run_turn(fresh_state(), text, tmp_path, progress))
    constraints = result["state"]["constraints"]
    assert result["searches"] == 1 and len(searches) == 1
    assert constraints.get("compatibility") == expected_compatibility
    if "倍思" in text:
        assert searches == [query]
        assert constraints["brand"]["include"] == ["倍思"]
        assert constraints["budget"] == {"max_cents": 3000}


def test_gaming_followup_searches_rewritten_query_and_publishes_cards(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    state = fresh_state()
    state.update(query="华为手机", constraints={"brand": {"include": ["华为"]}, "category": "手机"})
    stages, queries = [], []
    product = {"id": "kuaisearch:1", "title": "华为手机", "price_cents": 10000, "match_status": "match"}

    async def model(self, kind, request):
        stages.append(request["stage"])
        assert request["stage"] == "update_plan"
        return {"results": [{"output": {"update": {"query": "适合打游戏的华为手机"},
                "decision": {"action": "search", "tool": "local.search"}}}]}

    async def search(phases, query, constraints, prior_ids, replay_id):
        queries.append(query)
        assert constraints["brand"]["include"] == ["华为"]
        return [product], [], {"counts": {}, "query": query}

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime, "search", search)
    result = asyncio.run(runtime.run_turn(state, "我要适合打游戏的", tmp_path, progress))
    assert queries == ["适合打游戏的华为手机"] and stages == ["update_plan"]
    assert result["searches"] == result["tool_calls"] == 1
    assert result["answer_mode"] == "cards_only" and result["decision"]["text"] == ""
    assert result["products"][0]["id"] == product["id"]


def test_empty_search_returns_once_and_preserves_budget(monkeypatch, tmp_path):
    monkeypatch.delenv("SEARCH_AGENT_V2_MERGE_CALLS", raising=False)
    state = fresh_state()
    state.update(query="华为手机", constraints={"budget": {"max_cents": 100000}})
    original = copy.deepcopy(state)
    stages, calls = [], []

    async def model(self, stage, payload, validate):
        stages.append(stage)
        if stage == "update":
            return validate({})
        assert stage == "plan"
        return validate({"action": "search", "tool": "local.search"})

    async def search(phases, query, constraints, prior_ids, replay_id):
        calls.append((query, constraints))
        return [], [], {"counts": {}, "query": query}

    monkeypatch.setattr(runtime.LocalPhases, "llm", model)
    monkeypatch.setattr(runtime, "search", search)
    result = asyncio.run(runtime.run_turn(state, "查手机", tmp_path, progress))
    assert stages == ["update", "plan"] and calls == [("华为手机", original["constraints"])]
    assert result["answer_mode"] == "verified_empty_summary" and result["products"] == []
    assert state == original


def test_llm_budget_evidence_uses_yuan_without_changing_storage():
    state=fresh_state();state["constraints"]={"budget":{"max_cents":100000}}
    product={"id":"kuaisearch:1","title":"华为手机","price_cents":53300,"match_status":"match"}
    assert runtime.compact_state(state)["budget_yuan"]=={"max":1000.0}
    visible=runtime.compact_evidence({product["id"]:product})[product["id"]]
    assert visible["demo_price_yuan"]==533.0 and "price_cents" not in visible
    assert product["price_cents"]==53300
    assert visible["display_index"]==1


def test_product_id_is_not_a_display_ordinal():
    assert runtime.display_text("可先看第1636041款，不是第3款",{"kuaisearch:57716":{},"kuaisearch:1636041":{}})=="可先看第2款，不是第3款"


def test_malformed_json_gets_one_repair_with_original_output(tmp_path):
    from agent.app.search_agent_v2.core import Decision
    phases=runtime.LocalPhases(tmp_path,progress);calls=[]
    async def captured_run(kind,payload):
        calls.append(copy.deepcopy(payload))
        if len(calls)==1:return {"results":[{"output":None,"raw":'{"action":"answer"'}]}
        return {"results":[{"output":{"action":"answer","reason":"问候","text":"你好"}}]}
    phases.run=captured_run
    result=asyncio.run(phases.llm("plan",{"user":"你好"},Decision.model_validate))
    assert result.action=="answer" and len(calls)==2
    assert calls[1]["payload"]["invalid_output"]=='{"action":"answer"'


def test_duplicate_search_stops_without_second_execution(monkeypatch,tmp_path):
    class FakePhases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            if stage=="update":return validate({"query":"手机","changes":[]})
            return validate({"action":"search", "tool": "local.search","reason":"缺证据","search_query":"手机"})
    count=0
    async def fake_search(*args):
        nonlocal count
        count+=1
        return [],[],{"counts":{},"query":"手机"}
    monkeypatch.setattr(runtime,"LocalPhases",FakePhases);monkeypatch.setattr(runtime,"search",fake_search)
    result=asyncio.run(runtime.run_turn(fresh_state(),"手机",tmp_path,progress))
    assert count==1 and result["decision"]["action"]=="answer"
    assert result["tool_calls"]==1


def test_invalid_model_delta_does_not_mutate_state(monkeypatch,tmp_path):
    class FakePhases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            return validate({"query":"手机","changes":[{"field":"budget","op":"set","value":{"max_cents":1},"source_text":"不限预算"}]})
    monkeypatch.setattr(runtime,"LocalPhases",FakePhases)
    state=fresh_state();original=copy.deepcopy(state)
    with pytest.raises(ValueError):asyncio.run(runtime.run_turn(state,"不限预算",tmp_path,progress))
    assert state==original


def test_old_shown_product_can_be_read_after_budget_change(monkeypatch,tmp_path):
    product={"id":"kuaisearch:1","title":"华为手机","price_cents":90000}
    state=fresh_state();state.update(query="华为手机",shown=[product["id"]],evidence={product["id"]:product})
    class FakeCatalog:
        def resolve(self,*args):return {}
        def get(self,*args):return [copy.deepcopy(product)]
        def close(self):pass
    class FakePhases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            if stage=="update":return validate({"references":[1],"changes":[{"field":"budget","op":"set","value":{"max_cents":50000},"source_text":"500元以内"}]})
            if stage=="plan":return validate({"action":"read_products", "tool": "local.read_products","reason":"用户指代旧商品","product_ids":[product["id"]]})
            assert payload["evidence"][product["id"]]["match_status"]=="conflict"
            return validate({"action":"answer","reason":"超出新预算","text":"第一款的演示价格高于新的预算。","product_ids":[product["id"]],"citations":[{"id":product["id"],"quote":"华为手机"}]})
    monkeypatch.setattr(runtime,"Catalog",FakeCatalog);monkeypatch.setattr(runtime,"LocalPhases",FakePhases)
    result=asyncio.run(runtime.run_turn(state,"预算500元以内，第一个还合适吗",tmp_path,progress))
    assert result["tool_calls"]==1 and result["searches"]==0
    assert result["products"][0]["match_status"]=="conflict"


def test_supplementary_query_after_reading_is_not_replaced_by_old_query(monkeypatch,tmp_path):
    product={"id":"kuaisearch:1","title":"华为手机"}
    state=fresh_state();state.update(query="华为手机",shown=[product["id"]])
    called=[]
    class FakeCatalog:
        def resolve(self,*args):return {}
        def get(self,*args):return [copy.deepcopy(product)]
        def close(self):pass
    class FakePhases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            if stage=="update":return validate({"references":[1]})
            if stage=="plan":return validate({"action":"read_products", "tool": "local.read_products","reason":"读取","product_ids":[product["id"]]})
            if not called:return validate({"action":"search", "tool": "local.search","reason":"补查参数","search_query":"华为手机续航"})
            return validate({"action":"answer","reason":"仍无数据","text":"无法确认实测续航。","citations":[{"id":product["id"],"quote":"华为手机"}]})
    async def fake_search(phases,query,*args):
        called.append(query);return [copy.deepcopy(product)],[],{"counts":{}}
    monkeypatch.setattr(runtime,"Catalog",FakeCatalog);monkeypatch.setattr(runtime,"LocalPhases",FakePhases);monkeypatch.setattr(runtime,"search",fake_search)
    result=asyncio.run(runtime.run_turn(state,"第一个续航呢",tmp_path,progress))
    assert called==["华为手机续航"] and result["tool_calls"]==2


def test_resolved_selection_and_display_ordinals_survive_reading(monkeypatch,tmp_path):
    shown=["kuaisearch:1","kuaisearch:2","kuaisearch:3"]
    state=fresh_state();state.update(query="手机",shown=shown)
    selected=[]
    class FakeCatalog:
        def resolve(self,*args):return {}
        def get(self,ids):
            selected.extend(ids);return [{"id":pid,"title":"手机"} for pid in ids]
        def close(self):pass
    class FakePhases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            if stage=="update":return validate({"references":[1,3]})
            if stage=="plan":
                with pytest.raises(ValueError):
                    validate({"action":"read_products","tool":"local.read_products","product_ids":[shown[1]]})
                return validate({"action":"read_products","tool":"local.read_products","product_ids":[shown[0],shown[2]]})
            assert payload["completed_tool"]["product_ids"]==[shown[0],shown[2]]
            assert [p["display_index"] for p in payload["evidence"].values()]==[1,3]
            with pytest.raises(ValueError):validate({"action":"read_products", "tool": "local.read_products","reason":"重复读取","product_ids":[shown[0]]})
            return validate({"action":"answer","reason":"无续航数据","text":"无法确认续航。","citations":[{"id":shown[0],"quote":"手机"}]})
    monkeypatch.setattr(runtime,"Catalog",FakeCatalog);monkeypatch.setattr(runtime,"LocalPhases",FakePhases)
    result=asyncio.run(runtime.run_turn(state,"比较第一个和第三个",tmp_path,progress))
    assert selected==[shown[0],shown[2]] and result["state"]["shown"]==shown
    assert [p["display_index"] for p in result["products"]]==[1,3]

def test_omitted_model_fields_are_not_filled_from_user_text(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    async def llm(self, stage, payload, validate):
        assert stage == "update_plan"
        assert set(payload) == {"user", "state", "evidence"}
        return validate({"update": {}, "decision": {"action": "clarify", "text": "请问需要哪款？"}})

    monkeypatch.setattr(runtime.LocalPhases, "llm", llm)
    result = asyncio.run(runtime.run_turn(fresh_state(), "华为手机，八百元以内", tmp_path, progress))
    assert result["state"]["constraints"] == {} and result["state"]["query"] == ""
    assert result["searches"] == 0
