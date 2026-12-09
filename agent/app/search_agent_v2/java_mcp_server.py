"""Local, stateless Streamable HTTP boundary for read-only commerce operations."""
from contextlib import asynccontextmanager
from contextvars import ContextVar
import hmac
import os
from typing import Annotated, Literal

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.responses import Response

from ..api.browser_identity import _java
from ..java_http import close_java_client, start_java_client

_identity = ContextVar("commerce_request_identity", default=None)
PositiveId = Annotated[int, Field(gt=0, le=2**63-1, strict=True)]
Names = Annotated[list[Annotated[str, Field(min_length=1, max_length=160)]], Field(min_length=1, max_length=256)]


class CatalogFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    brands: Names | None = None
    excludedBrands: Names | None = None
    level1: Names | None = None
    level2: Names | None = None
    level3: Names | None = None
    minPrice: int | None = Field(default=None, ge=0)
    maxPrice: int | None = Field(default=None, ge=0)
    documentIds: list[PositiveId] | None = Field(default=None, min_length=1, max_length=256)


class SourceIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["kuaisearch"]
    sourceItemId: str = Field(pattern=r"^[1-9][0-9]{0,11}$")
    rawSha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def build_app(key: str, *, java=_java, own_pool=True):
    if len(key) < 32 or not key.isascii():
        raise ValueError("Set a private GUIDE_MCP_KEY of at least 32 ASCII characters")

    @asynccontextmanager
    async def pool(server):
        if not own_pool:
            yield {}
            return
        await start_java_client()
        try:
            yield {}
        finally:
            await close_java_client()

    server = MCPServer("guide-java", version="1.0", lifespan=pool)
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    async def request(method, path, **kwargs):
        try:
            return {"status": 200, "data": await java(method, path, **kwargs)}
        except HTTPException as exc:
            return {"status": exc.status_code}

    @server.tool(annotations=read)
    async def filter_products(filters: CatalogFilter) -> dict:
        """按品牌、品类、人民币分及可选倒排候选 ID 批量筛选。"""
        params = filters.model_dump(exclude_none=True)
        if not params.keys() - {"documentIds"} or params.get("minPrice", 0) > params.get("maxPrice", 2**63-1):
            return {"status": 400}
        if "documentIds" in params:
            params["documentIds"] = ",".join(map(str, params["documentIds"]))
        return await request("GET", "/api/products/guide-candidates", params=params)

    @server.tool(annotations=read)
    async def get_products(product_ids: Annotated[list[PositiveId], Field(min_length=1, max_length=10)]) -> dict:
        """批量读取 Java 商品资料，最多十件。"""
        return await request("POST", "/api/products/resolve", body={"productIds": product_ids})

    @server.tool(annotations=read)
    async def get_offers(identities: Annotated[list[SourceIdentity], Field(min_length=1, max_length=20)]) -> dict:
        """按已核验的来源和摘要批量读取库存和展示报价，最多二十件。"""
        return await request("POST", "/api/products/resolve-sources", body={
            "identities": [item.model_dump() for item in identities],
            "includeOffers": True, "displayOnly": True, "nativeKeys": True})

    @server.tool(annotations=read)
    async def get_purchase_view(product_id: PositiveId) -> dict:
        """查看历史订单商品的当前可购状态。"""
        return await request("GET", f"/api/products/{product_id}/purchase-view")

    @server.tool(annotations=read)
    async def list_my_orders(cursor: str | None = None) -> dict:
        """分页读取当前登录用户的订单，身份来自本次请求。"""
        token = _identity.get()
        if not token:
            return {"status": 401}
        params = {"size": "100"}
        if cursor:
            params["cursor"] = cursor
        return await request("GET", "/api/orders/page", access_token=token, params=params)

    app = server.streamable_http_app(stateless_http=True, json_response=True)

    async def guarded(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = Headers(scope=scope)
        if "origin" in headers or not hmac.compare_digest(headers.get("x-guide-key", "").encode(), key.encode()):
            return await Response(status_code=403)(scope, receive, send)
        bearer = headers.get("authorization", "")
        reset = _identity.set(bearer[7:] if bearer.startswith("Bearer ") else None)
        try:
            await app(scope, receive, send)
        finally:
            _identity.reset(reset)

    return guarded


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(build_app(os.environ["GUIDE_MCP_KEY"]), host="127.0.0.1",
                port=int(os.environ.get("GUIDE_MCP_PORT", "18792")), access_log=False)
