import json

from jsonschema import Draft202012Validator
import pytest

from agent.app.search_agent_v2 import skills
from agent.app.search_agent_v2.contracts import Decision, Delta
from agent.app.search_agent_v2.jd_phones import SOURCE, catalog_query, search_args
from agent.app.search_agent_v2.prompts import messages
from agent.app.search_agent_v2.requirements import apply_delta, fresh_state, reference_ordinals
from agent.app.search_agent_v2.schemas import output_schema


NAME = "phone-buying-guide"


def test_catalog_only_at_planning_then_body_in_current_turn():
    context = {"user": "京东 3000 元以内适合打游戏的手机", "state": fresh_state()}
    plan = messages("update_plan", context)
    assert NAME in plan[0]["content"] and skills.REGISTRY[NAME].description in plan[0]["content"]
    body = skills.load_skill(NAME)
    assert "# 手机选购指南" in body and "# 手机选购指南" not in str(plan)
    completed = messages("phone_compare", {**context, "loaded_skill": {"name": NAME, "content": body}})
    assert "# 手机选购指南" in completed[1]["content"] and NAME not in completed[0]["content"]
    assert NAME not in str(messages("plan", {"user": "找保温杯", "state": fresh_state()}))
    assert "# 手机选购指南" not in str(messages("update_plan", context))


def test_skill_loaded_only_from_registered_directory(tmp_path, monkeypatch):
    folder = tmp_path / "example"
    folder.mkdir()
    file = folder / "SKILL.md"
    header = "---\nname: example\ndescription: 选购平板\n---\n"
    file.write_text(header + "启动时正文", encoding="utf8")
    monkeypatch.setattr(skills, "REGISTRY", skills.discover_skills(tmp_path))
    file.write_text(header + "调用时正文", encoding="utf8")
    assert skills.load_skill("example") == "调用时正文"
    with pytest.raises(ValueError):
        skills.load_skill("../example")
    file.write_text(header.replace("选购平板", "已修改") + "新正文", encoding="utf8")
    with pytest.raises(ValueError):
        skills.load_skill("example")
    with pytest.raises(ValueError):
        skills.load_skill("未注册")


def test_merged_skill_and_filter_only_search_preserve_old_contract():
    user = "京东 3000 元以内适合打游戏的手机"
    validator = Draft202012Validator(output_schema("update_plan", {"user": user, "state": fresh_state()}))
    update = {"query": "适合打游戏的手机", "changes": [
        {"field": "category", "source_text": user, "value": "手机"},
        {"field": "budget", "source_text": user, "value": {"max_cents": 300000}}]}
    previous = {"action": "search", "tool": "jd.search_phones", "title_keyword": ""}
    assert "load_skill" not in Decision(**previous).model_dump()
    for action in [previous, {**previous, "load_skill": NAME}]:
        validator.validate({"update": update, "decision": action})
        assert search_args(catalog_query(Decision(**action), update["query"]),
                           {"budget": {"max_cents": 300000}}) == {"max_cents": 300000}
    for bad in [{**previous, "load_skill": "unknown"}, {"action": "answer", "load_skill": NAME},
                {"action": "search", "tool": "local.search", "load_skill": NAME}]:
        with pytest.raises(ValueError):
            Decision(**bad)
        assert not validator.is_valid({"update": update, "decision": bad})


@pytest.mark.parametrize(("text", "expected"), [
    ("刚才推荐的前三款，哪款散热最好？", [1, 2, 3]), ("比较前两台", [1, 2]),
    ("这批商品的前 3 件呢", [1, 2, 3]), ("前十款，哪个好？", list(range(1, 11))),
    ("上轮第一款和前三款的价格", [1, 2, 3]), ("介绍第4款和前两款", [4, 1, 2]),
    ("请帮我推荐前三款", []), ("京东手机销量排名前三款", []), ("帮我找前十台手机", []),
    ("刚才的前11款", []), ("刚才的前零台", []), ("手机壳有前三款优惠吗", [])])
def test_reference_scope(text, expected):
    assert reference_ordinals(text) == expected


def test_display_order_and_repeated_load_guard():
    state = {**fresh_state(), "query": "手机", "catalog_source": SOURCE,
             "shown": ["jd:44", "jd:2", "jd:1", "jd:3"], "constraints": {"category": "手机"}}
    user = "刚才推荐的前三款，哪款散热最好？"
    payload = {"state": state, "user": user}
    assert apply_delta(state, Delta(), user)["references"] == state["shown"][:3]
    with pytest.raises(ValueError):
        apply_delta(state, Delta(references=[3, 2, 1]), user)
    with pytest.raises(ValueError):
        apply_delta(state, Delta(), "比较前五款")
    decision = {"action": "read_products", "tool": "jd.get_phone", "load_skill": NAME,
                "product_ids": state["shown"][:3], "read_context": "task"}
    Draft202012Validator(output_schema("plan", payload)).validate(decision)
    missing = {k:v for k,v in decision.items() if k != "load_skill"}
    assert not Draft202012Validator(output_schema("plan", payload)).is_valid(missing)
    assert Draft202012Validator(output_schema("plan", dict(payload,user="第三款多少钱"))).is_valid(missing)
    assert not Draft202012Validator(output_schema("plan", {**payload, "loaded_skill": {"name": NAME}})).is_valid(decision)


def test_comparison_must_cite_mapped_item_specific_evidence():
    payload = {"unresolved_ids": ["jd:3"], "products": [
        {"id": f"jd:{i}", "model_key": f"model-{i}",
         "facts": [{"evidence_id": f"e{i}", "value": "处理器"}, {"evidence_id": f"b{i}", "value": "电池"}]}
        for i in (1, 2, 3)]}
    first = {"id": "jd:1", "evidence_ids": ["e1"]}
    value = {"comparison": "recommend", "picks": [first]}
    assert skills.validate_phone_compare(value, payload) == value
    for invalid in [[{**first, "evidence_ids": ["e2"]}], [{**first, "evidence_ids": ["e1", "e1"]}],
                    [{"id": "jd:3", "evidence_ids": ["e3"]}], [first, {**first, "evidence_ids": ["b1"]}],
                    [{**first, "text": "未经核验的比较"}], []]:
        with pytest.raises(ValueError):
            skills.validate_phone_compare({**value, "picks": invalid}, payload)
    empty = {"comparison": "insufficient", "picks": []}
    assert skills.validate_phone_compare(empty, {"products": []}) == empty
    assert "jd:3" not in json.dumps(output_schema("phone_compare", payload))
