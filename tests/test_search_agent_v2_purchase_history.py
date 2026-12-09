import asyncio

import pytest
from fastapi import HTTPException

from agent.app.search_agent_v2 import purchase_history as history


def test_purchase_question_is_distinct_from_catalog_search():
    assert history.purchase_subject("我上次买的保温杯是什么？") == "保温杯"
    assert history.purchase_subject("帮我找一款保温杯") is None
    assert history.purchase_subject("找一款比我上次买的保温杯便宜的") is None


def test_last_paid_match_across_all_pages(monkeypatch):
    def order(number, day, title="保温杯", status="PAID"):
        return {"id": number, "orderNo": number, "paidAt": f"2026-12-{day:02}T10:00:00",
                "status": status, "payableMinor": 3000, "currency": "CNY",
                "items": [{"itemType": "PRODUCT", "itemId": 17, "titleSnapshot": title, "quantity": 1}]}

    async def read(method, path, *, access_token, params):
        assert (method, path, access_token) == ("GET", "/api/orders/page", "own-session")
        if "cursor" in params:
            assert params["cursor"] == "second-page"
            return {"orders": [order("last-paid", 4)], "hasMore": False}
        return {"orders": [order("old", 1), order("cancelled", 5, status="CANCELLED"),
                           order("unrelated", 6, title="耳机")], "nextCursor": "second-page", "hasMore": True}

    monkeypatch.setattr(history, "_java", read)
    result = asyncio.run(history.latest_purchase("保温杯", "own-session"))
    assert result["orderNo"] == "last-paid"
    assert result["items"] == [{"itemId": "17", "title": "保温杯", "quantity": 1}]
    assert asyncio.run(history.latest_purchase("键盘", "own-session")) is None


@pytest.mark.parametrize(("http_status", "card_status"), [(404, "delisted"), (503, "unverified")])
def test_unavailable_product_preserves_order_identity(monkeypatch, http_status, card_status):
    async def read(method, path):
        assert (method, path) == ("GET", "/api/products/17/purchase-view")
        raise HTTPException(http_status)

    monkeypatch.setattr(history, "_java", read)
    result = asyncio.run(history.current_card({"itemId": "17", "title": "当时的商品名"}))
    assert result == {"itemId": "17", "title": "当时的商品名", "status": card_status}
