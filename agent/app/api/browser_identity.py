"""Thin compatibility transport to Java-owned browser identity and business APIs.

Python owns Agent/workspace Redis data only. Java owns browser sessions and refresh.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
from typing import Any

import httpx
import redis.asyncio as redis
from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..settings import settings
from ..java_http import java_connection, start_java_client, close_java_client


COOKIE_NAME = "commerce_demo_session"
CSRF_HEADER = "X-CSRF-Token"
router = APIRouter(prefix="/api/commerce-demo", tags=["电商全链路 Demo"])
_client: redis.Redis | None = None


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=8, max_length=128)


def _redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.from_url(settings.redis_url, decode_responses=True)
    return _client


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _require_enabled() -> None:
    if settings.commerce_demo_enabled is not True:
        raise HTTPException(status_code=404, detail="commerce demo disabled")


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if origin == expected:
        return
    # Browsers commonly omit Origin on same-origin GET. Fetch Metadata keeps
    # the session-restore endpoint from becoming a cross-site CSRF rotator.
    if origin is None and request.headers.get("sec-fetch-site") in {"same-origin", "none"}:
        return
    raise HTTPException(status_code=403, detail="same-origin request required")


async def _java(
    method: str,
    path: str,
    *,
    access_token: str | None = None,
    body: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    from ..backend_observer import observer_headers, observe_response, begin_call
    headers.update(observer_headers())
    if access_token is not None:
        headers["Authorization"] = f"Bearer {access_token}"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    timing = begin_call(body, params)
    from ..search_agent_v2.quote_trace import current_batch
    batch = current_batch.get() if path == "/api/products/resolve-sources" else None
    if batch:
        request_id = batch.dispatch()
        if "X-Backend-Observer-Key" in headers:
            from ..backend_observer import register_quote_call
            headers["X-Quote-Batch-Id"] = request_id
            register_quote_call(method,path,timing,batch.id,request_id)
    try:
        async with java_connection(timeout=5.0) as client:
            response = await client.request(method, f"{settings.backend_base_url}{path}", headers=headers, json=body, params=params)
    except asyncio.CancelledError:
        if batch: observe_response(None, method, path, timing, cancelled=True)
        raise
    except httpx.HTTPError as exc:
        observe_response(None, method, path, timing)
        raise HTTPException(status_code=503, detail="Java authority unavailable") from exc
    observe_response(response, method, path, timing)
    if batch: batch.mark("http_returned", status=response.status_code)
    if response.status_code in {401, 403}:
        raise HTTPException(status_code=response.status_code, detail="authentication rejected")
    if response.status_code >= 500:
        raise HTTPException(status_code=503, detail="Java authority unavailable")
    if response.status_code >= 400:
        try:
            error = response.json().get("message")
        except (ValueError, AttributeError):
            error = None
        # Preserve the authority's client-error meaning: in particular an
        # invalid cursor is 400, a missing order is 404, and rate limiting is
        # 429. Do not forward arbitrary upstream headers or response bodies.
        retry_after = response.headers.get("Retry-After")
        headers = (
            {"Retry-After": retry_after}
            if response.status_code == 429 and retry_after is not None
            else None
        )
        raise HTTPException(
            status_code=response.status_code,
            detail=error if isinstance(error, str) and error else "Java authority rejected request",
            headers=headers,
        )
    try:
        root = response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Java authority returned invalid JSON") from exc
    if type(root) is not dict or root.get("success") is not True or "data" not in root:
        raise HTTPException(status_code=502, detail="Java authority returned invalid contract")
    return root["data"]


async def _load_session(session_id: str | None, csrf: str | None = None) -> dict[str, Any]:
    """Resolve Java's opaque session. Python owns no login or refresh state."""
    _require_enabled()
    if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
        raise HTTPException(401, "authentication required")
    base = settings.browser_authority_base_url.rstrip("/")
    secret = settings.browser_service_token
    if not base or len(secret) < 32:
        raise HTTPException(503, "Java browser authority is not configured")
    result = None
    for authority in dict.fromkeys([base, settings.browser_authority_fallback_url.rstrip('/')]):
        if not authority:
            continue
        try:
            async with java_connection(timeout=5.0) as client:
                result = await client.request("POST", authority + "/internal/browser-session/resolve",
                    headers={"X-Browser-Service-Token": secret}, json={"sessionId": session_id, "csrfToken": csrf})
            if result.status_code < 500:
                break
        except httpx.HTTPError:
            continue
    if result is None:
        raise HTTPException(503, "Java authority unavailable")
    if result.status_code >= 400:
        try:
            detail = result.json().get("detail", "authentication rejected")
        except (ValueError, AttributeError):
            detail = "authentication rejected"
        raise HTTPException(result.status_code, detail)
    try:
        value = result.json()
        required = {"accessToken", "userId", "username", "sessionBinding"}
        if not isinstance(value, dict) or set(value) != required or any(not isinstance(value[k], str) or not value[k] for k in required):
            raise ValueError("invalid identity envelope")
        if value["sessionBinding"] != _digest(session_id):
            raise ValueError("identity binding mismatch")
        return value
    except ValueError as exc:
        raise HTTPException(502, "identity authority invalid") from exc


def _require_guest_csrf(expected: str, csrf: str | None) -> None:
    if csrf is None or len(csrf) > 256 or not hmac.compare_digest(
        expected, _digest(csrf)
    ):
        raise HTTPException(status_code=403, detail="csrf validation failed")


async def optional_browser_authorization(
    request: Request,
    csrf: str | None = Header(default=None, alias=CSRF_HEADER),
) -> str | None:
    """Resolve an opt-in browser session into a server-only Bearer header.

    No commerce cookie means normal API behavior is unchanged.  When the
    cookie is present, same-origin and CSRF checks are mandatory because an
    exact chat confirmation can perform a write.
    """

    session_id = request.cookies.get(COOKIE_NAME)
    if not session_id:
        return None
    _require_same_origin(request)
    session = await _load_session(session_id, csrf)
    return f"Bearer {session['accessToken']}"


async def _browser_proxy(path: str, request: Request, response: Response, body=None):
    """Compatibility transport only. Java sets cookies and owns all auth rules."""
    _require_enabled()
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in {"host", "origin", "sec-fetch-site", "cookie", "x-csrf-token"}}
    try:
        async with java_connection(timeout=10.0) as client:
            upstream = await client.request(request.method, settings.backend_base_url.rstrip("/") + "/api/browser/" + path,
                headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Java authority unavailable") from exc
    for value in upstream.headers.get_list("set-cookie"):
        response.headers.append("Set-Cookie", value)
    response.headers["Cache-Control"] = "no-store"
    try:
        value = upstream.json()
    except ValueError as exc:
        raise HTTPException(502, "identity authority invalid") from exc
    if upstream.status_code >= 400:
        detail = value.get("detail") or value.get("message") or "authentication rejected"
        raise HTTPException(upstream.status_code, detail)
    allowed = ({"authenticated", "username", "csrfToken"} if path in {"login", "register", "me"}
               else {"loggedOut"} if path == "logout" else {"enabled", "paymentSimulationEnabled"})
    if not isinstance(value, dict) or set(value) != allowed:
        raise HTTPException(502, "identity authority invalid")
    return value


@router.get("/capability")
async def capability(request: Request, response: Response):
    return await _browser_proxy("capability", request, response)


@router.post("/register")
async def register(body: Credentials, request: Request, response: Response):
    return await _browser_proxy("register", request, response, body.model_dump())


@router.post("/login")
async def login(body: Credentials, request: Request, response: Response):
    return await _browser_proxy("login", request, response, body.model_dump())


@router.get("/me")
async def me(request: Request, response: Response):
    return await _browser_proxy("me", request, response)


@router.post("/logout")
async def logout(request: Request, response: Response):
    return await _browser_proxy("logout", request, response)


@router.get("/orders/page")
@router.get("/orders/{order_reference}")
@router.post("/payments/{payment_id}/simulate-success")
async def business_compatibility(request: Request, response: Response) -> dict[str, Any]:
    from .browser_proxy import forward
    response.headers['Cache-Control'] = 'no-store'
    return await forward(request, request.url.path.removeprefix('/api/commerce-demo'))


__all__ = [
    "COOKIE_NAME",
    "CSRF_HEADER",
    "optional_browser_authorization",
    "router",
]
