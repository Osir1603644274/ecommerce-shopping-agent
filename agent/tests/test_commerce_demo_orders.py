"""The old commerce-demo endpoints delegate browser order access to Java."""
import httpx
import pytest
from fastapi import HTTPException

from app.api import commerce_demo
from .test_commerce_demo_api import async_test, app_and_redis, install_transport


@async_test
async def test_order_compatibility_keeps_cookie_origin_and_exact_cursor(app_and_redis, monkeypatch):
    app, _ = app_and_redis
    payload = {"orders": [{"id": "order-1", "items": []}], "nextCursor": "next.signature", "hasMore": True}
    def authority(request):
        assert request.url.path == "/api/browser/orders/page"
        assert request.url.params.multi_items() == [("status", "PENDING_PAYMENT"), ("cursor", "encoded+signature&still-cursor")]
        assert request.headers["Cookie"] == "commerce_demo_session=opaque"
        assert request.headers["Origin"] == "http://testserver"
        assert request.headers[commerce_demo.CSRF_HEADER] == "session-csrf"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json=payload)
    install_transport(monkeypatch, authority)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        client.cookies.set(commerce_demo.COOKIE_NAME, "opaque")
        response = await client.get("/api/commerce-demo/orders/page",
            params={"status": "PENDING_PAYMENT", "cursor": "encoded+signature&still-cursor"},
            headers={"Origin": "http://testserver", commerce_demo.CSRF_HEADER: "session-csrf", "Authorization": "Bearer ignored"})
    assert response.status_code == 200
    assert response.json() == payload
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 503])
@async_test
async def test_order_compatibility_propagates_authority_rejection(app_and_redis, monkeypatch, status):
    app, store = app_and_redis
    def authority(request):
        assert request.url.path == "/api/browser/orders/order-1"
        return httpx.Response(status, json={"detail": "authority rejection"}, headers={"Retry-After": "4"})
    install_transport(monkeypatch, authority)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.get("/api/commerce-demo/orders/order-1")
    assert response.status_code == status
    assert response.json() == {"detail": "authority rejection"}
    assert response.headers.get("Retry-After") == ("4" if status == 429 else None)
    assert store.values == {}


@async_test
async def test_java_helper_transmits_bearer_and_url_encoded_query(monkeypatch):
    original_client = httpx.AsyncClient
    monkeypatch.setattr(commerce_demo.settings, "backend_base_url", "http://java-authority")

    def java_transport(request):
        assert request.url.host == "java-authority"
        assert request.url.path == "/api/orders/page"
        assert request.url.params["cursor"] == "signed+value&userId=not-an-extra-param"
        assert list(request.url.params) == ["size", "cursor"]
        assert request.headers["Authorization"] == "Bearer server-only-jwt"
        return httpx.Response(200, json={"success": True, "data": {"orders": [], "hasMore": False, "nextCursor": None}})

    monkeypatch.setattr(commerce_demo.httpx, "AsyncClient", lambda **kwargs: original_client(
        transport=httpx.MockTransport(java_transport), **kwargs
    ))
    result = await commerce_demo._java(
        "GET", "/api/orders/page", access_token="server-only-jwt",
        params={"size": "20", "cursor": "signed+value&userId=not-an-extra-param"},
    )
    assert result["orders"] == []


@pytest.mark.parametrize("upstream, expected", [(400, 400), (401, 401), (403, 403), (404, 404), (409, 409), (422, 422), (429, 429), (500, 503), (503, 503)])
@async_test
async def test_java_errors_keep_client_status_and_rate_limit_retry_after(monkeypatch, upstream, expected):
    original_client = httpx.AsyncClient
    monkeypatch.setattr(commerce_demo.settings, "backend_base_url", "http://java-authority")
    transport = httpx.MockTransport(lambda request: httpx.Response(
        upstream, json={"success": False, "message": "authority message"},
        headers={"Retry-After": "12", "Set-Cookie": "unsafe=upstream-cookie"},
    ))
    monkeypatch.setattr(commerce_demo.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    with pytest.raises(HTTPException) as caught:
        await commerce_demo._java("GET", "/api/orders/page")
    assert caught.value.status_code == expected
    if upstream == 429:
        assert caught.value.headers == {"Retry-After": "12"}
    else:
        assert caught.value.headers is None
    if upstream in {401, 403}:
        assert caught.value.detail == "authentication rejected"
    elif upstream >= 500:
        assert caught.value.detail == "Java authority unavailable"
    else:
        assert caught.value.detail == "authority message"


