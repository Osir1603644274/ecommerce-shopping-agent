from agent.app.search_agent_v2.tool_cache import FrozenToolCache


def test_scores_follow_exact_scoring_inputs_while_live_quotes_are_not_cached():
    cache=FrozenToolCache(2)
    product={'id':'a','title':'手机','brand':'华为','categories':['二手手机'],'price_cents':10000}
    request={'tool':'ce','query':'手机','products':[product]}
    cache.put(request,{'scores':{'a':.4}})
    product['price_cents']=20000
    assert cache.get(request)=={'scores':{'a':.4}}
    product['title']='运动鞋'
    assert cache.get(request) is None
    assert cache.get({'stage':'update_plan','user':'手机'}) is None
    assert cache.get({'tool':'din','user':'a'}) is None


def test_repeated_recall_does_not_store_candidates():
    cache = FrozenToolCache()
    for dense_only in (True, False):
        request = {"tool": "recall", "query": "手机", "dense_only": dense_only}
        cache.put(request, {"routes": {"dpr": ["1"]}})
        assert cache.get(request) is None
    assert not cache.entries


def test_repeated_bm25_runs_the_index_twice(monkeypatch):
    import asyncio
    from unittest.mock import Mock
    from agent.app.search_agent_v2 import latency

    index = Mock()
    index.search.side_effect = [["1"], ["2"]]
    monkeypatch.setattr(latency, "_lexical", index)
    for expected in (["1"], ["2"]):
        ids, _, hit = asyncio.run(latency.bm25("手机", with_cache_status=True))
        assert ids == expected
        assert not hit
    assert index.search.call_count == 2


def test_score_subset_follows_candidate_order_and_exact_inputs():
    cache = FrozenToolCache()
    a = {"id": "a", "title": "雨伞", "brand": "", "categories": ["雨具"], "price_cents": 100}
    b = {**a, "id": "b", "title": "折叠雨伞"}
    c = {**a, "id": "c", "title": "长柄雨伞"}
    batch = {"tool": "ce", "query": "雨伞", "products": [a, b]}
    cache.put(batch, {"scores": [0.4, 0.7], "model": "test"})
    subset = {**batch, "products": [b, c, {**a, "price_cents": 200}]}
    assert cache.score_subset(subset) == ([0.7, None, 0.4], {"model": "test"})
    assert cache.score_subset({**subset, "query": "折叠伞"}) == ([None, None, None], {})
    assert cache.score_subset({**batch, "products": [{**a, "title": "直柄伞"}]}) == ([None], {})
