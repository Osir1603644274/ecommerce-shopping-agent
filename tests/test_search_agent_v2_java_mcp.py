"""Real MCP over loopback, with a deterministic Java boundary for regression tests."""
import asyncio
from contextlib import asynccontextmanager
import secrets
import socket

import httpx
import pytest
import uvicorn
from fastapi import HTTPException

from agent.app.search_agent_v2 import catalog_scope, commerce, guide_mcp, purchase_history
from agent.app.search_agent_v2.java_mcp_server import build_app


def test_embedded_loopback_lifetime(monkeypatch):
    monkeypatch.setenv("GUIDE_JAVA_TRANSPORT", "mcp")
    monkeypatch.delenv("GUIDE_MCP_KEY", raising=False)

    async def exercise():
        await guide_mcp.start_java_tools()
        try:
            client = guide_mcp.java_tools()
            assert client.ready and client.url.startswith("http://127.0.0.1:")
            await guide_mcp.start_java_tools()
            assert guide_mcp.java_tools() is client
            server, task, sock = guide_mcp._embedded
        finally:
            await guide_mcp.close_java_tools()
        assert task.done() and sock.fileno() == -1 and client.http.is_closed
        assert guide_mcp._embedded is None and guide_mcp._client is None

    asyncio.run(exercise())


@asynccontextmanager
async def running(java):
    key = secrets.token_hex(24)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(build_app(key, java=java), log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        client = guide_mcp.JavaTools(port, key)
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("MCP did not start")
                    await asyncio.sleep(.01)
            yield client
        finally:
            await client.close()
            server.should_exit = True
            await asyncio.wait_for(task, 8)


def test_mcp_batch_catalog_quote_and_detail(monkeypatch):
    calls = []

    async def java(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path.endswith("/guide-candidates"):
            return kwargs["params"]["documentIds"].split(",")[:2]
        if path.endswith("/resolve"):
            return [{"id": i} for i in kwargs["body"]["productIds"]]
        assert path == "/api/products/resolve-sources"
        return [{**row, "productId": row["sourceItemId"], "offer": {
            "priceMinor": 177, "currency": "CNY", "canPurchase": True,
            "available": 2, "kind": "DEMO"}} for row in kwargs["body"]["identities"]]

    async def exercise():
        async with running(java) as client:
            monkeypatch.setattr(guide_mcp, "_client", client)
            monkeypatch.setenv("GUIDE_JAVA_TRANSPORT", "mcp")
            monkeypatch.setattr(catalog_scope, "posting_page", lambda *_: (["41", "42", "43"], 3))
            monkeypatch.setattr(commerce, "enabled", lambda: True)
            monkeypatch.setattr(commerce, "_identities", lambda products: [
                {"source": "kuaisearch", "sourceItemId": p["id"], "rawSha256": "a"*64} for p in products])
            rpc_methods = []
            async def observe(request):
                import json
                rpc_methods.append(json.loads(request.content)["method"])
            client.http.event_hooks["request"].append(observe)
            ids = []
            await catalog_scope.collect_ids({"titleTerm": "手机", "maxPrice": 100000}, ids)
            assert ids == ["41", "42"]
            assert calls[0][2]["params"] == {"documentIds": "41,42,43", "maxPrice": 100000}
            products = [{"id": str(i)} for i in range(1, 22)]
            result = await commerce.enrich(products)
            assert [r["id"] for r in result] == [p["id"] for p in products]
            assert all(r["price_cents"] == 177 for r in result)
            assert sorted(len(c[2]["body"]["identities"]) for c in calls[1:]) == [1, 20]
            assert all(c[2]["body"]["displayOnly"] for c in calls[1:])
            details = await client.call_tool("get_products", {"product_ids": list(range(1, 11))})
            assert len(details) == 10 and len(calls) == 4
            assert rpc_methods.count("tools/list") == rpc_methods.count("initialize") == 1
            assert rpc_methods.count("tools/call") == 4
            with pytest.raises(HTTPException):
                await client.call_tool("get_products", {"product_ids": list(range(1, 12))})
            assert len(calls) == 4
    asyncio.run(exercise())


def test_concurrent_users_headers_only_and_no_write_tools(monkeypatch):
    async def java(method, path, **kwargs):
        if path.endswith("/purchase-view"):
            raise HTTPException(404)
        assert method == "GET" and path == "/api/orders/page"
        user = kwargs["access_token"]
        await asyncio.sleep(.01)
        if user == "expired":
            raise HTTPException(401)
        if "cursor" not in kwargs["params"]:
            return {"orders": [], "hasMore": True, "nextCursor": "page2"}
        return {"orders": [{"id": 1, "orderNo": user[-1], "paidAt": "2026-11-02T10:00:00",
                             "payableMinor": 177, "status": "PAID", "currency": "CNY",
                             "items": [{"itemType": "PRODUCT", "itemId": 41, "quantity": 1,
                                        "titleSnapshot": "蓝色保温杯"}]}], "hasMore": False}

    async def exercise():
        async with running(java) as client:
            monkeypatch.setattr(guide_mcp, "_client", client)
            monkeypatch.setenv("GUIDE_JAVA_TRANSPORT", "mcp")
            async def check_body(req):
                assert b"synthetic-user-" not in req.content
            client.http.event_hooks["request"].append(check_body)
            rows = await asyncio.gather(*(purchase_history.latest_purchase("保温杯", "synthetic-user-"+n)
                                          for n in "AB"))
            assert [r["orderNo"] for r in rows] == ["A", "B"]
            assert (await purchase_history.current_card(rows[0]["items"][0]))["status"] == "delisted"
            for token in (None, "expired"):
                with pytest.raises(HTTPException) as exc:
                    await client.call_tool("list_my_orders", {}, token=token)
                assert exc.value.status_code == 401
            with pytest.raises(ValueError):
                await guide_mcp.dispatch("java", client, "create_order", {})
            async with httpx.AsyncClient(trust_env=False) as anon:
                assert (await anon.post(client.url, json={})).status_code == 403
            assert (await client.http.post(client.url, headers={"Origin": "https://example.org"}, json={})).status_code == 403

    asyncio.run(exercise())
