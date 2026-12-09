import pytest

from agent.app.search_agent_v2.core import (
    Delta, apply_delta, explicit_budget_bounds, filter_product, fresh_state, ground_delta, quoted_amounts, reference_ordinals,
)
from agent.app.search_agent_v2.iphone_case import apple_case_request
from agent.app.search_agent_v2.schemas import output_schema


def test_repeated_historical_fields_do_not_block_current_explicit_reference():
    state={**fresh_state(),'query':'华为手机','shown':['kuaisearch:11','kuaisearch:22'],
           'constraints':{'brand':{'include':['华为'],'exclude':[]},'budget':{'max_cents':80000}}}
    delta=Delta.model_validate({'changes':[{'field':'brand','value':{'include':['华为']},'source_text':'旧消息华为'}]})
    grounded,notes=ground_delta(state,delta,'第1款续航多久？')
    assert not grounded.changes and grounded.references==[1] and notes
    revised=apply_delta(state,grounded,'第1款续航多久？')
    assert revised['constraints']==state['constraints'] and revised['references']==['kuaisearch:11']


def test_new_budget_and_reference_remain_subject_to_source_validation():
    state=fresh_state()
    schema=output_schema('update_plan',{'user':'手机一千元以下','explicit_amounts_cents':[100000],'state':state})
    branch=schema['$defs']['Change']['oneOf'][0]
    assert branch['properties']['source_text']=={'const':'手机一千元以下'}
    from jsonschema import Draft202012Validator
    validator = Draft202012Validator(branch["properties"]["value"])
    assert validator.is_valid({"max_cents":100000})
    assert not validator.is_valid({"max_cents":1000})
    assert not validator.is_valid({"max_cents":-1})


def test_explicit_search_budget_survives_an_omitted_model_field():
    text = "想找888毫升无糖可乐，50元以内，只要这个容量。"
    state = fresh_state()
    delta = Delta(query="无糖可乐 888毫升")
    grounded, _ = ground_delta(state, delta, text, recover_search_budget=True)
    assert apply_delta(state, grounded, text)["constraints"]["budget"] == {"max_cents": 5000}


def test_skateboard_search_keeps_style_and_grounds_the_product_category():
    text = "有没有超级炫酷好看的滑板呀？我六十岁了想耍一耍"
    state = {**fresh_state(), "query": "香蕉", "constraints": {"category": "水果"}}
    delta = Delta(query="滑板", new_topic=True, changes=[
        {"field": "category", "value": "运动器材", "source_text": text},
    ])

    grounded, _ = ground_delta(state, delta, text)
    revised = apply_delta(state, grounded, text)

    assert revised["query"] == "超级炫酷好看的滑板"
    assert revised["constraints"] == {"category": "滑板"}


@pytest.mark.parametrize(("text", "query", "expected"), [
    ("想找一款磨砂的台灯", "台灯", "磨砂的台灯"),
    ("找双面的胶带", "胶带", "双面的胶带"),
    ("找三百元以下的台灯", "台灯", "台灯"),
    ("有没有不是炫酷风格的滑板", "滑板", "滑板"),
])
def test_product_description_recovery_only_copies_literal_positive_modifiers(text, query, expected):
    grounded, _ = ground_delta(fresh_state(), Delta(query=query), text)
    assert grounded.query == expected


def test_huawei_game_then_new_only_retains_target_and_filters_used_products():
    state = fresh_state()
    for text, query in [("华为手机", "华为手机"), ("要适合打游戏的", "打游戏"), ("不要二手的", "二手手机")]:
        grounded, _ = ground_delta(state, Delta(query=query), text)
        state = apply_delta(state, grounded, text)
    assert state["query"] == "华为手机 游戏"
    assert state["constraints"] == {"brand": {"include": ["华为"], "exclude": []}, "category": "手机", "condition": "new"}
    assert filter_product({"title": "华为手机99新"}, {"condition": "new"}, {})[0] == "conflict"
    assert filter_product({"title": "华为手机95新款"}, {"condition": "new"}, {})[0] == "unknown"
    assert filter_product({"title": "华为全新手机"}, {"condition": "new"}, {})[0] == "match"
    grounded, _ = ground_delta(state, Delta(), "新旧不限")
    assert "condition" not in apply_delta(state, grounded, "新旧不限")["constraints"]


def test_currency_range_cannot_silently_drop_lower_bound():
    state=fresh_state();text='找500到1000元的华为手机'
    delta=Delta.model_validate({'changes':[{'field':'budget','value':{'max_cents':100000},'source_text':text}]})
    grounded,_=ground_delta(state,delta,text)
    assert apply_delta(state,grounded,text)['constraints']['budget']=={'min_cents':50000,'max_cents':100000}
    assert explicit_budget_bounds('500元以下，同时至少1000元')=={'max_cents':50000,'min_cents':100000}
    assert explicit_budget_bounds('至少3000元，又不能超过1000元。')=={'max_cents':100000,'min_cents':300000}
    assert explicit_budget_bounds('至少8GB内存，128GB存储')=={}


@pytest.mark.parametrize(("text", "cents"), [
    ("别超过180元。", 18000), ("一百元封顶。", 10000), ("预算最高二百五。", 25000),
    ("不要超过400元。", 40000), ("预算最高一千二百元。", 120000), ("把上限降到450元。", 45000),
])
def test_colloquial_budget_ceiling_stays_a_hard_bound(text, cents):
    state = {**fresh_state(), "query": "台灯"}
    delta = Delta(changes=[{"field": "budget", "value": {"max_cents": cents}, "source_text": text}])
    grounded, _ = ground_delta(state, delta, text)
    assert explicit_budget_bounds(text) == {"max_cents": cents}
    assert apply_delta(state, grounded, text)["constraints"]["budget"] == {"max_cents": cents}


@pytest.mark.parametrize("text", ["预算这条去掉。", "价格随意。"])
def test_explicit_release_overrides_a_model_budget_patch_with_null(text):
    state = {**fresh_state(), "query": "台灯", "constraints": {"budget": {"max_cents": 10000}, "category": "台灯"}}
    delta = Delta(changes=[{"field": "budget", "value": None, "source_text": text}])
    grounded, _ = ground_delta(state, delta, text)
    assert apply_delta(state, grounded, text)["constraints"] == {"category": "台灯"}


def test_dimension_cannot_override_explicit_currency_bound():
    text = "先看下24寸显示器，1500元内"
    delta = Delta(query="24寸显示器", changes=[{"field": "budget", "value": {"max_cents": 2400}, "source_text": text}])
    grounded, _ = ground_delta(fresh_state(), delta, text)
    assert apply_delta(fresh_state(), grounded, text)["constraints"]["budget"] == {"max_cents": 150000}


def test_single_budget_ceiling_does_not_inherit_invented_floor():
    text = "只要1元以内的，不能超过。"
    state = {**fresh_state(), "query": "雨伞"}
    delta = Delta(changes=[{"field": "budget", "value": {"min_cents": 100, "max_cents": 100}, "source_text": text}])
    grounded, _ = ground_delta(state, delta, text)
    assert apply_delta(state, grounded, text)["constraints"]["budget"] == {"max_cents": 100}


def test_followup_condition_does_not_cancel_a_committed_budget_or_certify_mixed_flavors():
    text = "先找无糖可乐888ml，50元以内，如果规格信息不全再问我。"
    grounded, _ = ground_delta(fresh_state(), Delta(query="无糖可乐 888ml"), text, recover_search_budget=True)
    state = apply_delta(fresh_state(), grounded, text)
    assert state["constraints"]["budget"] == {"max_cents": 5000}
    assert filter_product({"title": "无糖可乐 888ml"}, {}, {}, query=state["query"])[0] == "match"
    assert filter_product({"title": "无糖可乐 888ml 原味无糖随机发"}, {}, {}, query=state["query"])[0] == "unknown"
    assert filter_product({"title": "可口可乐雪碧芬达无糖888ml*2瓶"}, {}, {}, query=state["query"])[0] == "unknown"


def test_exact_volume_survives_packaging_followup_and_checks_titles():
    state = {**fresh_state(), "query": "纯净水 500ml"}
    text = "要一整箱。"
    grounded, _ = ground_delta(state, Delta(query="纯净水 整箱"), text)
    query = apply_delta(state, grounded, text)["query"]
    assert query == "纯净水 整箱 500ml"
    assert filter_product({"title": "纯净水 0.5L x 12瓶"}, {}, {}, query=query)[0] == "match"
    assert filter_product({"title": "纯净水 550ml"}, {}, {}, query=query)[0] == "conflict"
    assert filter_product({"title": "纯净水 整箱"}, {}, {}, query=query)[0] == "unknown"
    assert filter_product({"title": "纯净水 330/500ml*24瓶"}, {}, {}, query=query)[0] == "unknown"
    assert filter_product({"title": "天然矿泉水 500ml*24瓶"}, {}, {}, query=query)[0] == "unknown"


def test_approximate_amount_stays_a_target_and_explicit_restart_discards_old_brand():
    state=fresh_state();text='想买华为手机，大概一千元。'
    delta=Delta.model_validate({'query':'华为手机','changes':[{'field':'budget','value':{'max_cents':100000},'source_text':text}]})
    grounded,_=ground_delta(state,delta,text)
    assert apply_delta(state,grounded,text)['constraints']['budget']=={'target_cents':100000}
    old={**state,'query':'华为手机','constraints':{'category':'手机','brand':{'include':['华为'],'exclude':[]},'budget':{'max_cents':80000}}}
    text='不买手机了，重新开始，找200元以下的运动鞋。'
    delta=Delta.model_validate({'query':'运动鞋','changes':[{'field':'category','value':'运动鞋','source_text':text},
        {'field':'budget','value':{'max_cents':20000},'source_text':text},{'field':'brand','value':{'exclude':['华为']},'source_text':text}]})
    grounded,_=ground_delta(old,delta,text);revised=apply_delta(old,grounded,text)
    assert revised['constraints']=={'category':'运动鞋','budget':{'max_cents':20000}}


def test_same_amount_can_change_from_cap_to_target_and_short_ordinals_are_preserved():
    state={**fresh_state(),'constraints':{'budget':{'max_cents':100000}}}
    text='一千只是目标，不是硬上限。'
    delta=Delta.model_validate({'changes':[{'field':'budget','value':{'max_cents':100000},'source_text':text}]})
    grounded,_=ground_delta(state,delta,text)
    assert apply_delta(state,grounded,text)['constraints']['budget']=={'target_cents':100000}
    assert reference_ordinals('比较第1和第2款')==[1,2]
    assert reference_ordinals('第一个、第三个')==[1,3]


@pytest.fixture
def phone_state():
    return {
        **fresh_state(),
        "query": "苹果手机",
        "shown": ["kuaisearch:11"],
        "constraints": {
            "category": "手机",
            "brand": {"include": ["苹果"], "exclude": []},
            "budget": {"max_cents": 300000},
        },
    }


def test_explicit_carry_keeps_budget_and_removes_stale_brand(phone_state):
    text = "算了，不看苹果手机了，帮我找无糖可乐，888毫升，预算照旧"
    delta = Delta(query="无糖可乐 888毫升", new_topic=True, changes=[
        {"field": "category", "value": "饮料", "source_text": text},
        {"field": "budget", "value": {"max_cents": 300000}, "source_text": "预算照旧"},
    ])
    revised = apply_delta(phone_state, delta, text)
    assert revised["query"] == "无糖可乐 888毫升"
    assert revised["constraints"] == {"category": "饮料", "budget": {"max_cents": 300000}}


def test_capacity_and_price_keep_distinct_units(phone_state):
    text = "不找手机了，换成无糖可乐，容量至少1.5L，20元以内"
    delta = Delta(query="无糖可乐", changes=[
        {"field": "category", "value": "饮料", "source_text": text},
        {"field": "budget", "value": {"max_cents": 2000}, "source_text": text},
    ])
    grounded, _ = ground_delta(phone_state, delta, text)
    revised = apply_delta(phone_state, grounded, text)

    assert quoted_amounts(text) == {2000}
    assert revised["query"] == "无糖可乐 至少1.5L"
    assert revised["constraints"] == {"category": "饮料", "budget": {"max_cents": 2000}}
    bad_budget = Delta(changes=[
        {"field": "budget", "value": {"target_cents": 150}, "source_text": text},
    ])
    with pytest.raises(ValueError, match="不在原文明示金额"):
        apply_delta(fresh_state(), bad_budget, text)


def test_capacity_bound_alone_does_not_create_budget(phone_state):
    text = "算了，给我找无糖可乐，容量不超过８８８ｍｌ"
    delta = Delta(query="无糖可乐", changes=[
        {"field": "category", "value": "饮料", "source_text": text},
        {"field": "budget", "value": {"max_cents": 88800}, "source_text": text},
    ])
    grounded, _ = ground_delta(phone_state, delta, text)
    revised = apply_delta(phone_state, grounded, text)

    assert revised["query"] == "无糖可乐 不超过８８８ｍｌ"
    assert revised["constraints"] == {"category": "饮料"}


def test_same_product_budget_change_and_reference_survive_never_mind(phone_state):
    budget_text = "算了，苹果手机预算改到2500元以内"
    update = Delta(query="苹果手机", changes=[
        {"field": "budget", "value": {"max_cents": 250000}, "source_text": budget_text},
    ])
    grounded, _ = ground_delta(phone_state, update, budget_text)
    revised = apply_delta(phone_state, grounded, budget_text)
    assert not grounded.new_topic
    assert revised["constraints"] == {**phone_state["constraints"], "budget": {"max_cents": 250000}}

    question = "算了，第1款的续航呢"
    grounded, _ = ground_delta(revised, Delta(), question)
    result = apply_delta(revised, grounded, question)
    assert not grounded.new_topic
    assert result["references"] == ["kuaisearch:11"]
    assert result["constraints"] == revised["constraints"]


def test_iphone_reply_can_continue_legacy_case_state_and_keep_case_requirements():
    state = fresh_state()
    state.update(query="红色苹果手机壳", constraints={
        "category": "手机壳",
        "brand": {"include": ["苹果"], "exclude": []},
        "budget": {"max_cents": 3000},
    })
    delta = Delta(query="红色苹果 iPhone 15 Pro 手机壳", changes=[
        {"field": "compatibility", "value": {"brand": "苹果", "model": "iPhone 15 Pro"}, "source_text": "15 Pro"}])
    revised = apply_delta(state, delta, "15 Pro")
    assert revised["query"] == delta.query
    assert revised["constraints"] == {
        "category": "手机壳", "brand": {"include": ["苹果"], "exclude": []},
        "budget": {"max_cents": 3000},
        "compatibility": {"brand": "苹果", "model": "iPhone 15 Pro"},
    }


def test_case_device_is_cleared_when_replacing_it_with_the_phone_itself():
    state = fresh_state()
    state.update(query="倍思苹果手机壳", constraints={
        "category": "手机壳",
        "brand": {"include": ["倍思"], "exclude": []},
        "compatibility": {"brand": "苹果", "model": "iPhone 15 Pro"},
    })
    text = "算了，换成苹果手机本体"
    delta = Delta(query="苹果手机", changes=[{"field": "category", "value": "手机", "source_text": text}])
    grounded, _ = ground_delta(state, delta, text)
    revised = apply_delta(state, grounded, text)

    assert grounded.new_topic
    assert revised["constraints"] == {"category": "手机", "brand": {"include": ["苹果"], "exclude": []}}


def test_case_model_can_be_explicitly_released_without_switching_product_type():
    state = {**fresh_state(), "query": "iPhone 13 手机壳", "constraints": {
        "category": "手机壳", "compatibility": {"brand": "苹果", "model": "iPhone 13"},
    }}
    text = "先不用限定型号，我想看苹果手机壳的整体款式。"
    grounded, _ = ground_delta(state, Delta(query=state["query"]), text)
    revised = apply_delta(state, grounded, text)
    assert revised["constraints"]["compatibility"] == {"brand": "苹果"}
    assert "13" not in revised["query"] and "手机壳" in revised["query"]


@pytest.mark.parametrize(("reply", "model"), [
    ("型号是十四，基础版", "iPhone 14"), ("苹果十二，普通款", "iPhone 12"), ("14 Pro Max 那一款", "iPhone 14 Pro Max"),
])
def test_colloquial_case_requests_and_device_replies(reply, model):
    assert apple_case_request(fresh_state(), "给我苹果手机配个壳。") is not None
    state = {**fresh_state(), "query": "苹果手机壳", "constraints": {"category": "手机壳", "compatibility": {"brand": "苹果"}}}
    assert apple_case_request(state, reply).model == model


def test_a_different_iphone_variant_is_not_a_confirmed_compatible_model():
    conditions = {"compatibility": {"brand": "苹果", "model": "iPhone 15 Pro"}}
    assert filter_product({"title": "适用 iPhone 15 Pro 手机壳"}, conditions, {}) == ("match", [])
    assert filter_product({"title": "适用 iPhone 15 Pro Max 手机壳"}, conditions, {}) == (
        "unknown", ["标题未确认适配型号"],
    )


def test_chinese_case_model_keeps_an_explicit_budget():
    text = "苹果十三手机壳，二十元以内"
    state = fresh_state()
    delta = Delta(query="苹果十三手机壳", changes=[
        {"field": "budget", "value": {"max_cents": 2000}, "source_text": "二十元以内"},
    ])
    grounded, _ = ground_delta(state, delta, text)
    revised = apply_delta(state, grounded, text)

    assert quoted_amounts(text) == {2000}
    assert revised["query"] == "iPhone 13 手机壳"
    assert revised["constraints"]["budget"] == {"max_cents": 2000}
    assert revised["constraints"]["compatibility"] == {"brand": "苹果", "model": "iPhone 13"}


@pytest.mark.parametrize("text", ["苹果十三元以内的手机壳", "苹果三防手机壳", "苹果十二生肖手机壳"])
def test_case_model_ignores_chinese_numerals_in_prices_and_descriptions(text):
    assert apple_case_request(fresh_state(), text).model is None


def test_generation_schema_can_express_accessory_brand_and_device_separately():
    import jsonschema

    text = "倍思的 iPhone 15 Pro 手机壳，30元以内"
    schema = output_schema("update_plan", {"user": text, "state": fresh_state(), "explicit_amounts_cents": [3000]})
    update = {"query": "倍思 iPhone 15 Pro 手机壳", "changes": [
        {"field": "category", "value": "手机壳", "source_text": text},
        {"field": "brand", "value": {"include": ["倍思"]}, "source_text": text},
        {"field": "compatibility", "value": {"brand": "苹果", "model": "iPhone 15 Pro"}, "source_text": text},
        {"field": "budget", "value": {"max_cents": 3000}, "source_text": text},
    ]}
    jsonschema.validate({"update": update, "decision": {"action": "search", "tool": "local.search"}}, schema)
    assert len(Delta.model_validate(update).changes) == 4


@pytest.mark.parametrize(("title", "categories", "expected"), [
    ("华为Mate 70Pro+ 原封正品 未激活 旗舰游戏双卡智能手机 1TB", ["手机设备"], "match"),
    ("华为Pura X 原封国行正品 未激活手机", ["手机设备"], "match"),
    ("华为原封未激活手机", ["二手手机"], "conflict"),
    ("华为99新 原封正品 未激活手机", ["手机设备"], "conflict"),
    ("华为翻新 原封正品 未激活手机", ["手机设备"], "conflict"),
    ("华为新品当天发", ["手机设备"], "unknown"),
    ("华为新款手机", ["手机设备"], "unknown"),
    ("华为未激活手机", ["手机设备"], "unknown"),
    ("华为非原封 未激活手机", ["手机设备"], "unknown"),
    ("华为原封 非未激活手机", ["手机设备"], "unknown"),
    ("华为原封 未激活/已激活随机", ["手机设备"], "unknown"),
])
def test_condition_evidence_accepts_sealed_unactivated_but_keeps_conflicts(title, categories, expected):
    product = {"title": title, "categories": categories}
    assert filter_product(product, {"condition": "new"}, {})[0] == expected
