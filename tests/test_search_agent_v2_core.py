import pytest
from agent.app.search_agent_v2.core import (fresh_state, Delta, apply_delta, fuse,
    filter_product, final_rank, Decision, validate_citations, simulated_price)


def test_delta_retains_old_fields_and_removes_only_requested():
    state = fresh_state()
    state.update(query="红色华为手机", constraints={"budget": {"max_cents": 100000}, "brand": {"include": ["华为"]}}, shown=["a", "b", "c"])
    result = apply_delta(state, Delta(query="绿色华为手机", references=[1,3]), "换绿色，比较第一个和第三个")
    assert result["constraints"]["budget"]["max_cents"] == 100000
    assert result["references"] == ["a", "c"]
    result = apply_delta(result, Delta(changes=[{"field":"budget","op":"remove","source_text":"不限预算"}]), "不限预算")
    assert "budget" not in result["constraints"] and result["constraints"]["brand"]["include"] == ["华为"]
    assert state["query"] == "红色华为手机"


def test_duplicate_field_and_fabricated_source_rejected():
    c = {"field":"category","op":"set","value":"手机","source_text":"手机"}
    with pytest.raises(ValueError):
        apply_delta(fresh_state(), Delta(changes=[c,c]), "手机")
    with pytest.raises(ValueError):
        apply_delta(fresh_state(), Delta(changes=[c]), "你好")


def test_route_top10_addback_and_dedupe():
    a = ["a"] + [str(i) for i in range(100)]
    b = ["b"] + list(reversed(a[1:]))
    ids, added = fuse([a,b], limit=3, reserve=10)
    assert set(a[:10]+b[:10]) <= set(ids)
    assert len(ids) == len(set(ids)) and len(added) <= 20


def test_unknown_brand_is_not_conflict_but_known_other_is():
    constraints = {"brand":{"include":["华为"]}, "category":"手机", "budget":{"max_cents":100000}}
    resolved = {"brand":{"include":{"ids":["145"],"unresolved":[]}},"category":["3:168"]}
    p = {"brand_id":"2", "brand_known":False, "category_ids":["1:30","2:59","3:168"], "price_cents":90000}
    assert filter_product(p, constraints, resolved)[0] == "unknown"
    p.update(brand_id="146",brand_known=True)
    assert filter_product(p, constraints, resolved)[0] == "conflict"
    p.update(brand_id="145", category_ids=["1:30","2:59","3:57"])
    assert filter_product(p, constraints, resolved)[0] == "conflict"


def test_category_level_namespace_and_missing_leaf():
    p = {"category_ids":["1:168","2:59","3:57"]}
    assert filter_product(p,{"category":"手机"},{"category":["3:168"]})[0] == "conflict"
    p["category_ids"][-1] = "3:0"
    assert filter_product(p,{"category":"手机"},{"category":["3:168"]})[0] == "unknown"


def test_personalization_never_promotes_unknown_over_match():
    ps = [{"id":"a","match_status":"match"},{"id":"b","match_status":"unknown"}]
    ranked = final_rank(ps, [0,1], [0,1])
    assert ranked[0]["id"] == "a"
    assert final_rank(ps,[.2,.8],None)[0]["din_score"] is None


def test_citation_cannot_cross_products():
    decision = Decision(action="answer",reason="比较",citations=[{"id":"b","quote":"纯棉"}])
    with pytest.raises(ValueError):
        validate_citations(decision,{"a":{"title":"纯棉"},"b":{"title":"化纤"}})


def test_citation_restores_only_original_whitespace():
    evidence={"a":{"title":"华为畅享 70X 手机 256G"}}
    d=Decision(action="answer",reason="标题证据",citations=[{"id":"a","quote":"华为畅享70X手机256G"}])
    validate_citations(d,evidence)
    assert d.citations[0]["quote"]==evidence["a"]["title"]
    d.citations[0]["quote"]="华为畅享70X手机512G"
    with pytest.raises(ValueError):validate_citations(d,evidence)


def test_demo_price_stable():
    assert simulated_price("1","手机壳",[]) == simulated_price("1","手机壳",[])
    assert 900 <= simulated_price("1","手机壳",[]) <= 9900


def test_budget_unit_and_limit_need_user_evidence():
    c={"field":"budget","op":"set","value":{"max_cents":100000},"source_text":"一千元以内"}
    assert apply_delta(fresh_state(),Delta(changes=[c]),"一千元以内")["constraints"]["budget"]["max_cents"]==100000
    c["value"]={"max_cents":1000}
    with pytest.raises(ValueError):apply_delta(fresh_state(),Delta(changes=[c]),"一千元以内")
    c.update(value={"max_cents":150000},source_text="1500左右")
    with pytest.raises(ValueError):apply_delta(fresh_state(),Delta(changes=[c]),"1500左右")


def test_budget_subfield_merge_and_no_change_is_not_removal():
    state=fresh_state();state["constraints"]={"budget":{"max_cents":100000}}
    c={"field":"budget","op":"set","value":{"min_cents":50000},"source_text":"至少500元"}
    result=apply_delta(state,Delta(changes=[c]),"至少500元")
    assert result["constraints"]["budget"]=={"min_cents":50000,"max_cents":100000}
    with pytest.raises(ValueError):
        apply_delta(state,Delta(changes=[{"field":"budget","op":"remove","source_text":"预算不变"}]),"预算不变")


def test_brand_switch_cannot_reset_task_and_ordinal_cannot_disappear():
    state=fresh_state();state.update(query="华为手机",constraints={"category":"手机"},shown=["a","b"])
    with pytest.raises(ValueError):apply_delta(state,Delta(query="苹果手机",new_topic=True),"改苹果手机")
    with pytest.raises(ValueError):apply_delta(state,Delta(),"第二个详细说说")


def test_switching_phone_catalog_and_use_preserves_existing_filters():
    state = fresh_state()
    state.update(query="适合打游戏的华为手机", constraints={
        "category": "手机", "brand": {"include": ["华为"], "exclude": []},
        "budget": {"max_cents": 100000},
    })
    text = "帮我看一下 京东有没有适合拍照的手机"
    query = "适合拍照的华为手机"
    category = {"field": "category", "value": "手机", "source_text": text}
    with pytest.raises(ValueError, match="new_topic=false"):
        apply_delta(state, Delta(query=query, new_topic=True, changes=[category]), text)

    revised = apply_delta(state, Delta(query=query), text)
    assert revised["query"] == query
    assert revised["constraints"] == state["constraints"]


def test_brand_update_does_not_authorize_dropping_old_color():
    state=fresh_state();state.update(query="红色华为手机",constraints={"brand":{"include":["华为"]}})
    c={"field":"brand","op":"set","value":{"include":["苹果"]},"source_text":"改苹果"}
    with pytest.raises(ValueError):apply_delta(state,Delta(query="苹果手机",changes=[c]),"改苹果，其他不变")
    assert apply_delta(state,Delta(query="红色苹果手机",changes=[c]),"改苹果，其他不变")["query"]=="红色苹果手机"


def test_unmentioned_budget_is_preserved_by_grounding():
    from agent.app.search_agent_v2.core import ground_delta
    state=fresh_state();state.update(query="红色手机",constraints={"budget":{"max_cents":100000}})
    raw=Delta(query="绿色手机",changes=[{"field":"budget","op":"remove","source_text":"换绿色"}])
    grounded,notes=ground_delta(state,raw,"换绿色")
    assert notes and apply_delta(state,grounded,"换绿色")["constraints"]["budget"]["max_cents"]==100000


def test_budget_text_does_not_establish_used_condition():
    text = "一千元以下 适合打游戏的"
    delta = Delta(changes=[
        {"field": "budget", "value": {"max_cents": 100000}, "source_text": "一千元以下"},
        {"field": "condition", "value": "used", "source_text": text},
    ])
    state = apply_delta(fresh_state(), delta, text)
    assert state["constraints"]["budget"]["max_cents"] == 100000
    assert "condition" not in state["constraints"]
    assert state["normalization_notes"]
