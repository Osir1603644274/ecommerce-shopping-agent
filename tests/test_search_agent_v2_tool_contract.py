import pytest
from pydantic import ValidationError

from agent.app.search_agent_v2.contracts import Decision, Delta
from agent.app.search_agent_v2.evidence import validate_citations
from agent.app.search_agent_v2.facts import UnsupportedFact, validate_facts
from agent.app.search_agent_v2.jd_phones import requested_limit, search_args
from agent.app.search_agent_v2.presentation import compact_evidence
from agent.app.search_agent_v2.requirements import apply_delta, fresh_state


@pytest.mark.parametrize("proposal", [
    {"action": "search"},
    {"action": "read_products", "tool": "jd.search_phones"},
    {"action": "answer", "tool": "local.search"},
    {"action": "search", "tool": ["jd.search_phones", "local.search"]},
])
def test_only_one_matching_tool_can_be_dispatched(proposal):
    with pytest.raises(ValidationError):
        Decision.model_validate(proposal)


def test_brand_switch_must_reconcile_query_and_keeps_budget():
    prior = fresh_state()
    prior.update(query="苹果手机", constraints={"brand": {"include": ["苹果"]},
                  "budget": {"max_cents": 200000}, "category": "手机"})
    text = "不要苹果了，换成华为，预算不变"
    delta = Delta.model_validate({"changes": [{"field": "brand", "value": {"include": ["华为"]},
                                             "source_text": "换成华为"}]})
    with pytest.raises(ValueError, match="原品牌"):
        apply_delta(prior, delta, text)
    result = apply_delta(prior, delta.model_copy(update={"query": "华为手机"}), text)
    assert result["query"] == "华为手机"
    assert result["constraints"]["budget"] == {"max_cents": 200000}
    assert prior["query"] == "苹果手机"


def test_jd_native_filter_arguments_preserve_hard_constraints():
    params = search_args("手机", {"category":"手机","budget":{"min_cents":100000,"max_cents":200000},
        "brand":{"include":["华为","小米"],"exclude":["苹果"]},"condition":"new"})
    assert params == {"min_cents":100000,"max_cents":200000,"brands":["华为","小米"],
                      "exclude_brands":["苹果"],"condition":"new"}
    with pytest.raises(ValueError, match="手机本体"):
        search_args("手机壳", {"category":"手机壳"})
    assert requested_limit("给我找一款，查清商品毛重") == 1
    assert requested_limit("推荐三部手机") == 3
    assert requested_limit("介绍第三款") is None


def test_catalog_eligibility_and_continuation_use_the_model_selected_tool():
    from jsonschema import Draft202012Validator
    from agent.app.search_agent_v2 import jd_phones
    from agent.app.search_agent_v2.schemas import output_schema

    state = {"query":"适合打游戏的华为手机", "constraints":{"category":"手机",
             "brand":{"include":["华为"]}, "budget":{"max_cents":100000}}, "shown":[]}
    update = {"query":"适合拍照的华为手机"}
    jd = {"action":"search", "tool":"jd.search_phones", "title_keyword":""}
    local = {"action":"search", "tool":"local.search"}

    def valid(text, decision, delta=update, prior=state):
        schema = output_schema("update_plan", {"user":text, "state":prior})
        return Draft202012Validator(schema).is_valid({"decision":decision, "update":delta})

    text = "帮我看一下 京东有没有适合拍照的手机"
    assert valid(text, jd)
    assert not valid(text, {**jd, "analyze_results": True})
    assert not valid("找华为手机", {**local, "analyze_results": False})
    assert not valid(text, jd, {**update,"new_topic":True})
    short = "帮我看看京东有没有适合打游戏的"
    assert valid(short, jd)
    assert not valid(short, jd, {**update,"changes":[{"field":"compatibility","value":{"brand":"华为"},"source_text":short}]})
    assert not valid(short, jd, {**update,"changes":[{"field":"budget","value":{"max_cents":100000},"source_text":short}]})
    assert not valid(short, jd, {**update,"changes":[{"field":"budget","op":"remove","value":None,"source_text":short}]})
    release = "这次在京东找手机，预算不限"
    assert valid(release, jd, {**update,"changes":[{"field":"budget","op":"remove","value":None,"source_text":release}]})
    revised = "京东找华为手机，预算改到800元以内"
    assert valid(revised, jd, {**update,"changes":[{"field":"budget","value":{"max_cents":80000},"source_text":revised}]})
    assert valid("清空旧条件，重新开始在京东找手机", jd, {**update,"new_topic":True})
    assert valid("不看手机了，改找蓝牙耳机", local, {"query":"蓝牙耳机","new_topic":True,
                 "changes":[{"field":"category","value":"耳机","source_text":"不看手机了，改找蓝牙耳机"}]})
    assert valid("别查京东，查本地", local)
    assert valid("在JD看看手机", jd)
    assert valid("再看看适合拍照的", jd, prior={**state,"catalog_source":jd_phones.SOURCE})
    assert not valid("华为手机10000元以内", jd, prior=fresh_state())
    assert valid("华为手机10000元以内", local, prior=fresh_state())


def test_jd_separates_title_matching_from_the_shopping_goal():
    from agent.app.search_agent_v2.jd_phones import catalog_query

    filters = {"brand":{"include":["华为"]}, "budget":{"max_cents":100000}}
    decision = {"action":"search", "tool":"jd.search_phones"}
    goal = "适合拍照的华为手机"
    lookup = Decision(**decision, title_keyword="")
    assert search_args(catalog_query(lookup, goal), filters) == {"brand":"华为", "max_cents":100000}
    lookup = Decision(**decision, title_keyword="Mate 40")
    assert search_args(catalog_query(lookup, goal), filters)["query"] == "Mate 40"
    lookup = Decision(**decision, title_keyword="游戏")
    assert search_args(catalog_query(lookup, "适合打游戏的华为手机"), filters) == {
        "brand":"华为", "max_cents":100000, "query":"游戏"}
    assert catalog_query(Decision(**decision, search_query="P30"), goal) == "P30"
    with pytest.raises(ValidationError):
        Decision(**decision, search_query="其他", title_keyword="Mate 40")


def test_unrequested_jd_proposal_is_replanned_before_dispatch(monkeypatch, tmp_path):
    import asyncio
    from agent.app.search_agent_v2 import runtime

    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    stages = []
    async def model(self, kind, request):
        stages.append(request["stage"])
        if request["stage"] == "update_plan":
            output = {"update":{"query":"华为手机"}, "decision":{
                "action":"search", "tool":"jd.search_phones", "title_keyword":""}}
        else:
            assert "没有指定京东" in request["payload"]["validation_error"]
            output = {"action":"clarify", "text":"请问需要哪款手机？"}
        return {"results":[{"output":output}]}

    async def progress(event):
        pass

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    result = asyncio.run(runtime.run_turn(fresh_state(), "华为手机", tmp_path, progress))
    assert stages == ["update_plan", "plan"]
    assert result["tool_calls"] == 0
    assert result["decision"]["action"] == "clarify"


@pytest.mark.parametrize("keyword", ["", "Mate 40"])
def test_empty_jd_results_can_only_publish_the_checked_search_outcome(monkeypatch, tmp_path, keyword):
    import asyncio
    from agent.app.search_agent_v2 import runtime

    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    calls = []
    stages = []
    async def model(self, kind, request):
        stages.append(request["stage"])
        assert request["stage"] == "update_plan"
        output = {"update":{"query":"华为手机", "changes":[
            {"field":"brand", "value":{"include":["华为"]}, "source_text":"华为"},
            {"field":"budget", "value":{"max_cents":100000}, "source_text":"1000元以内"}]},
            "decision":{"action":"search", "tool":"jd.search_phones", "title_keyword":keyword}}
        return {"results":[{"output":output}]}

    async def empty_search(action, query, constraints, indices, directory, offset, on_dispatch, **kwargs):
        on_dispatch()
        calls.append(search_args(query, constraints))
        return []

    async def progress(event):
        pass

    monkeypatch.setattr(runtime.LocalPhases, "run", model)
    monkeypatch.setattr(runtime.jd_phones, "execute", empty_search)
    result = asyncio.run(runtime.run_turn(fresh_state(), "在京东找1000元以内的华为手机", tmp_path, progress))
    assert calls == [{"brand":"华为", "max_cents":100000, **({"query":keyword} if keyword else {})}]
    assert stages == ["update_plan"]
    assert result["answer_mode"] == "verified_empty_summary"
    assert result["products"] == []
    assert "没有找到" in result["decision"]["text"] and "1000 元" in result["decision"]["text"]


def test_model_number_is_not_a_budget():
    from agent.app.search_agent_v2.budget import quoted_amounts, explicit_budget_bounds

    assert quoted_amounts("在京东找华为 Mate 40 手机") == set()
    assert quoted_amounts("华为 Mate 40，预算3000元以内") == {300000}
    assert explicit_budget_bounds("华为P40，预算不超过3000元") == {"max_cents":300000}


def test_generation_grammar_exposes_only_dispatchable_ids_fields_and_prices():
    import jsonschema
    from agent.app.search_agent_v2.schemas import output_schema

    cards = {"jd:1":{"title":"甲","sampled_price_cents":100,"specs":{"商品毛重":"120g"}},
             "jd:2":{"title":"乙","sampled_price_cents":200}}
    payload = {"evidence":cards,"state":{"catalog_source":"jd_phone_dataset"},
               "remaining_searches":0,"remaining_tools":1,"already_read_ids":["jd:1"]}
    validator = jsonschema.Draft202012Validator(output_schema("evaluate",payload))
    read = {"action":"read_products","tool":"jd.get_phone","product_ids":["jd:2"],"read_context":"task"}
    assert validator.is_valid(read)
    assert not validator.is_valid({**read, "tool":"local.read_products"})
    assert not validator.is_valid({**read, "product_ids":["jd:1"]})
    assert not validator.is_valid({**read, "product_ids":["jd:1","jd:2"]})
    assert not validator.is_valid({"action":"search","tool":"jd.search_phones","title_keyword":""})
    cite = {"id":"jd:1","field":"specs.商品毛重","value":"120g"}
    answer = {"action":"answer","text":"第1款商品毛重为120g。","citations":[cite]}
    assert validator.is_valid(answer)
    assert not validator.is_valid({**answer, "citations":[{**cite,"id":"jd:2"}]})
    assert not validator.is_valid({**answer, "citations":[{**cite,"value":"130g"}]})


def test_published_system_prompt_document_matches_real_messages():
    import re
    from pathlib import Path
    from agent.app.search_agent_v2.prompts import messages

    doc = Path(__file__).resolve().parents[1] / "jd-phone-backend" / "导购系统提示词全文.md"
    blocks = re.findall(r"~~~text\n(.*?)\n~~~",doc.read_text(encoding="utf8"), re.S)
    expected = [messages(stage,{})[0]["content"] for stage in ("update_plan","update","plan","evaluate")]
    expected.append(messages("evaluate",{"read_context":"product"})[0]["content"])
    assert expected[-1] == messages("evaluate",{"read_context":"requirements"})[0]["content"]
    extra = messages("plan",{"evidence":{"sku":{}}})[0]["content"].removeprefix(expected[2]+"\n")
    assert blocks == [*expected, extra]


def test_compact_read_keeps_budget_when_current_question_mentions_it():
    from agent.app.search_agent_v2.presentation import read_answer_input, read_answer_decision
    plan = Decision(action="read_products",tool="jd.get_phone",product_ids=["jd:1"],read_context="product")
    cards = {"jd:1":{"display_index":1,"title":"手机","sampled_price_yuan":599,"budget_match":"within_range"}}
    state = {"budget_yuan":{"max":2000}}
    inputs = read_answer_input("2000元以内，查它的重量",plan,state,cards)
    assert inputs["requirements"] == {"budget_yuan":{"max":2000}}
    answer = {"action":"answer","text":"京东采集价599元，低于2000元预算。","citations":[{"id":"jd:1","quote":"手机"}]}
    read_answer_decision(answer,inputs["evidence"],inputs["requirements"]["budget_yuan"])
    assert "requirements" not in read_answer_input("介绍这款",plan,state,cards)


def test_jd_search_returns_cards_then_explicit_followup_reads_detail(monkeypatch,tmp_path):
    import asyncio
    from agent.app.search_agent_v2 import runtime
    from agent.app.search_agent_v2.jd_phones import card

    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS","true")
    seen = []
    calls = []
    async def model(self,kind,request):
        stage, payload = request["stage"], request["payload"]
        seen.append(stage)
        if stage == "update_plan" and not payload["state"]["shown"]:
            output = {"update":{"query":"手机"},"decision":{
                "action":"search","tool":"jd.search_phones","title_keyword":""}}
        elif stage == "update_plan":
            output = {"update":{"references":[2]}, "decision":{"action":"read_products","tool":"jd.get_phone",
                      "product_ids":["jd:2"],"read_context":"product"}}
        else:
            assert stage == "evaluate" and set(payload["evidence"]) == {"jd:2"}
            output = {"action":"answer","text":"第2款商品毛重为120g。","citations":[
                {"id":"jd:2","field":"specs.商品毛重","value":"120g"}]}
        return {"results":[{"output":output}]}

    async def execute(action,query,constraints,indices,directory,offset,on_dispatch,**kwargs):
        calls.append(action.tool)
        on_dispatch()
        ids = [1,2] if action.action == "search" else [int(action.product_ids[0][3:])]
        return [card({"id":str(i),"title":f"手机{i}","brand":"A","sampled_price_cents":10000,
                      "specs":{"商品毛重":"120g"} if action.action == "read_products" else {}},i,{}) for i in ids]
    async def progress(event):
        pass
    monkeypatch.setattr(runtime.LocalPhases,"run",model)
    monkeypatch.setattr(runtime.jd_phones,"execute",execute)
    first = asyncio.run(runtime.run_turn(fresh_state(),"查京东手机",tmp_path / "search",progress))
    assert seen == ["update_plan"] and calls == ["jd.search_phones"]
    assert first["answer_mode"] == "verified_card_summary" and len(first["products"]) == 2
    assert "历史采集价" in first["decision"]["text"]
    result = asyncio.run(runtime.run_turn(first["state"],"第二款商品毛重多少",tmp_path / "read",progress))
    assert seen == ["update_plan","update_plan","evaluate"] and calls == ["jd.search_phones","jd.get_phone"]
    assert result["answer_mode"] == "model" and result["tool_calls"] == 1
    assert result["state"]["shown"] == ["jd:1","jd:2"]
    assert result["decision"]["citations"][0]["field"] == "specs.商品毛重"


def test_evidence_citations_bind_values_source_and_budget_to_the_exact_product():
    cards = {"jd:1": {"id":"jd:1","display_index":1,"title":"甲手机","price_cents":120000,
                      "price_source":"jd_phone_dataset","specs":{"电池容量":"5000mAh"}},
             "jd:2": {"id":"jd:2","display_index":2,"title":"乙手机","price_cents":89900,
                      "price_source":"jd_phone_dataset","specs":{"电池容量":"4300mAh"}}}
    budget = {"max_cents":100000}
    verified = compact_evidence(cards,budget)
    assert [p["budget_match"] for p in verified.values()] == ["outside_range","within_range"]
    answer = Decision(action="answer",text="第1款详情记录的电池容量为5000mAh，京东采集价为1,200元。",
                      citations=[{"id":"jd:1","field":"specs.电池容量","value":"5000mAh"},
                                 {"id":"jd:1","field":"sampled_price_cents","value":120000}])
    validate_citations(answer,cards)
    validate_facts(answer,cards,budget=budget)
    for wrong in [{"id":"jd:2","field":"specs.电池容量","value":"5000mAh"},
                  {"id":"jd:1","field":"specs.续航时长","value":"12小时"},
                  {"id":"jd:1","field":"demo_price_cents","value":120000}]:
        with pytest.raises(ValueError):
            validate_citations(answer.model_copy(update={"citations":[wrong]}),cards)
    for wrong_text in ("第1款符合预算。","第1款本地演示价为1,200元。","第2款的续航为12小时。"):
        with pytest.raises(UnsupportedFact):
            validate_facts(answer.model_copy(update={"text":wrong_text}),cards,budget=budget)
