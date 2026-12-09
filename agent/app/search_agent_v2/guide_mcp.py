"""Bounded, read-only tool dispatch for the shopping loop."""
import asyncio
from contextvars import ContextVar
from functools import wraps
import time
from http.cookiejar import CookieJar
import itertools
import json
import os

from fastapi import HTTPException
import httpx

from ..java_http import NoCookies

JAVA = frozenset({"filter_products", "get_products", "get_offers", "get_purchase_view", "list_my_orders"})
TOOLS = {"java": JAVA, "jd": frozenset({"search_phones", "get_phone"})}
VERSION = "2025-11-25"
_directory = ContextVar("guide_tool_directory", default=None)


def trace_tools(run):
    @wraps(run)
    async def traced(state, text, directory, *args, **kwargs):
        binding = _directory.set(directory)
        try:
            return await run(state, text, directory, *args, **kwargs)
        finally:
            _directory.reset(binding)
    return traced


async def dispatch(provider, client, name, arguments, *, token=None):
    if name not in TOOLS.get(provider, ()) or (token is not None and (provider, name) != ("java", "list_my_orders")):
        raise ValueError("Unsupported guide tool or identity binding")
    if provider == "java":
        from .telemetry import record_event
        # Keep product identifiers, never user headers, order rows or cursor values.
        audit = ({"has_cursor":bool(arguments.get("cursor"))} if name == "list_my_orders" else
                 {"source_ids":[i["sourceItemId"] for i in arguments["identities"]]} if name=="get_offers" else arguments)
        started = time.perf_counter()
        status = "interrupted"
        try:
            data = await client.call_tool(name, arguments, token=token)
            status = "complete"
            return data
        finally:
            record_event(_directory.get(), "java_mcp_call", tool=name, arguments=audit, status=status,
                         seconds=time.perf_counter()-started)
    result = await client.call_tool(name, arguments)
    if result.is_error or not isinstance(result.structured_content, dict):
        raise RuntimeError("京东 MCP 未返回有效资料")
    return result.structured_content


class JavaTools:
    """Stateless Streamable HTTP JSON responses. Share sockets, never user headers."""
    def __init__(self, port, key, *, transport=None):
        if not key.isascii() or len(key) < 32 or not 1 <= port <= 65535:
            raise ValueError("Invalid local guide MCP configuration")
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.http = httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
            timeout=6, cookies=CookieJar(policy=NoCookies()),
            headers={"X-Guide-Key": key, "Accept": "application/json, text/event-stream",
                     "MCP-Protocol-Version": VERSION})
        self.ids = itertools.count(1)
        self.ready = False
        self.lock = asyncio.Lock()

    async def close(self):
        await self.http.aclose()

    async def rpc(self, method, params, token=None):
        packet = {"jsonrpc": "2.0", "method": method, "params": params}
        if method != "notifications/initialized":
            packet["id"] = next(self.ids)
        headers = {"Authorization": "Bearer " + token} if token else {}
        res = await self.http.post(self.url, json=packet, headers=headers)
        res.raise_for_status()
        if "id" not in packet:
            return
        reply = res.json()
        if (not isinstance(reply, dict) or reply.get("id") != packet["id"] or reply.get("jsonrpc") != "2.0"
                or not isinstance(reply.get("result"), dict) or "error" in reply):
            raise HTTPException(502, "Invalid MCP response")
        return reply["result"]

    async def discover(self):
        async with self.lock:
            if self.ready:
                return
            info = await self.rpc("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                                  "clientInfo": {"name": "shopping-guide", "version": "1"}})
            if info.get("protocolVersion") != VERSION or info["serverInfo"]["name"] != "guide-java":
                raise HTTPException(502, "Unexpected MCP service")
            await self.rpc("notifications/initialized", {})
            catalog = await self.rpc("tools/list", {})
            tools = catalog["tools"]
            if (catalog.get("nextCursor") or len(tools) != len(JAVA) or {t["name"] for t in tools} != JAVA
                    or any(t.get("annotations", {}).get("readOnlyHint") is not True for t in tools)):
                raise HTTPException(502, "Unexpected MCP tool catalog")
            self.ready = True

    async def call_tool(self, name, arguments, *, token=None):
        if name not in JAVA or (token is not None and name != "list_my_orders"):
            raise ValueError("Invalid Java tool")
        if name == "list_my_orders" and not token:
            raise HTTPException(401, "Login required")
        try:
            async with asyncio.timeout(7):
                await self.discover()
                result = await self.rpc("tools/call", {"name": name, "arguments": arguments}, token)
            if result.get("isError"):
                raise HTTPException(502, "MCP tool rejected the request")
            data = result.get("structuredContent")
            if data is None:
                data = json.loads(result["content"][0]["text"])
            status = data["status"]
            if type(status) is not int or status != 200:
                code = status if type(status) is int and 400 <= status <= 599 else 502
                raise HTTPException(code, "Java read failed")
            return data["data"]
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise HTTPException(504, "Java MCP timed out") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Java MCP unavailable") from exc
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            raise HTTPException(502, "Invalid Java tool response") from exc


_client = None
_embedded = None


async def start_java_tools():
    """Keep a single loopback MCP endpoint for the lifetime of this API worker."""
    global _client, _embedded
    if os.getenv("GUIDE_JAVA_TRANSPORT", "direct") != "mcp" or os.getenv("GUIDE_MCP_KEY"):
        client = java_tools()
        if client:
            await asyncio.wait_for(client.discover(), 7)
        return
    if _client is not None:
        return
    from contextlib import nullcontext
    import secrets
    import socket
    import uvicorn
    from .java_mcp_server import build_app

    class LocalServer(uvicorn.Server):
        # Only the parent API server may own OS shutdown handlers.
        def capture_signals(self):
            return nullcontext()

        def install_signal_handlers(self):
            pass

    key = secrets.token_hex(32)
    server = LocalServer(uvicorn.Config(build_app(key, own_pool=False), log_config=None,
                                      access_log=False, timeout_graceful_shutdown=3))
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        _client = JavaTools(sock.getsockname()[1], key)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        _embedded = (server, task, sock)
        async with asyncio.timeout(8):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Guide MCP failed to start")
                await asyncio.sleep(.01)
            await _client.discover()
    except BaseException:
        await close_java_tools()
        sock.close()
        raise


async def close_java_tools():
    global _client, _embedded
    client, _client = _client, None
    embedded, _embedded = _embedded, None
    try:
        if client is not None:
            await client.close()
    finally:
        if embedded:
            server, task, sock = embedded
            server.should_exit = True
            try:
                await asyncio.wait_for(task, 6)
            finally:
                sock.close()


def java_tools():
    global _client
    mode = os.getenv("GUIDE_JAVA_TRANSPORT", "direct")
    if mode == "direct":
        return None
    if mode != "mcp":
        raise ValueError("GUIDE_JAVA_TRANSPORT must be direct or mcp")
    if _client is None:
        _client = JavaTools(int(os.getenv("GUIDE_MCP_PORT", "18792")), os.getenv("GUIDE_MCP_KEY", ""))
    return _client
