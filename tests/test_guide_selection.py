"""Evidence must match the product, requested game, and published test conditions."""
import asyncio

import pytest

from agent.app.search_agent_v2 import phone_selection as phone, phone_wiki


def card(pid="jd:1", index=1):
    return dict(id=pid, display_index=index, price_cents=239900, title="测试手机", match_status="match")


def measurement(game, **kwargs):
    return dict(dict(field="gaming_fps", value="59 fps", authority="independent_test",
                     conditions=game+"，高画质 30 分钟", source_url="https://example.org/tests"), **kwargs)


def wiki(*facts):
    return {"models":[dict(item_ids=["jd:1"], model_key="demo", name="示例机型", facts=list(facts))]}


def test_requested_game_is_selected_before_fact_truncation():
    choices, sources = phone.selected_facts("打和平精英", [card()], wiki(measurement("原神"),measurement("和平精英")))
    assert len(choices)==1 and len(sources)==1
    assert "和平精英" in sources["e1"]["conditions"]


@pytest.mark.parametrize("bad", [dict(conditions=""),dict(authority="manufacturer_claim"),
                                  dict(source_url="file:///local"),dict(value="")])
def test_unsubstantiated_fps_excluded(bad):
    assert phone.selected_facts("游戏", [card()], wiki(measurement("原神", **bad))) == ([],{})


def test_conflicts_and_unrelated_specs_cannot_support_a_recommendation():
    data = wiki(measurement("原神"))
    for product in (dict(card(), match_status="conflict"),dict(card(), price_cents=None),card("jd:3")):
        assert phone.selected_facts("游戏", [product], data)==([],{})
    assert phone.selected_facts("拍照", [card()], data)==([],{})
    assert phone.selected_facts("游戏", [card()], dict(data,unresolved_ids=["jd:1"]))==([],{})


def test_unmatched_heat_tests_do_not_create_a_ranking():
    choices = {"picks":[{"id":"jd:1","evidence_ids":["e1"]}]}
    decision, cards, sources, mode = phone.render("哪款散热最好", choices, {}, [card()], search=False, limit=3)
    assert "无法判断" in decision.text and cards==[card()] and not sources and mode=="phone_insufficient"


def test_wiki_timeout_is_not_a_model_recommendation(tmp_path, monkeypatch):
    async def fail(*args):
        raise TimeoutError()
    monkeypatch.setattr(phone_wiki, "call_phone_tool", fail)
    calls=[]
    result = asyncio.run(phone.compare_phones(None,tmp_path,"游戏",[card()],{},search=True,
                                             limit=10,count_dispatch=lambda:calls.append(1)))
    assert calls==[1] and result[3]=="phone_unavailable" and not result[2]
    assert "暂时无法核验" in result[0].text
