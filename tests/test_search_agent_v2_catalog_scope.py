import asyncio

from agent.app.api import browser_identity
from agent.app.search_agent_v2 import catalog_scope


def test_price_filter_walks_beyond_first_text_page(monkeypatch):
    def page(term, after):
        assert term == "保温杯"
        return ([str(i) for i in range(1, 257)], 256) if not after else (["257"], 257)

    async def fetch(method, path, *, params):
        assert params["maxPrice"] == 2000
        return [pid for pid in params["documentIds"].split(",") if pid == "257"]

    monkeypatch.setattr(catalog_scope, "posting_page", page)
    monkeypatch.setattr(browser_identity, "_java", fetch)
    ids = []
    asyncio.run(catalog_scope.collect_ids({"titleTerm": "保温杯", "maxPrice": 2000}, ids))
    assert ids == ["257"]


def test_reference_to_requirements_does_not_narrow_scope():
    assert catalog_scope.only_shown("只在刚才那几款里找五百元以下的")
    assert not catalog_scope.only_shown("按刚才的要求找五百元以下的")
    assert not catalog_scope.only_shown("不要只在刚才那几款里找")
