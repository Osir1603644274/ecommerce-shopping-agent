"""Compatibility transport to Java's browser boundary. No business state or retries."""
from fastapi import HTTPException, Request
import httpx
from urllib.parse import quote
from ..settings import settings
from ..java_http import java_connection

async def forward(request: Request, path: str, body=None, *, method: str | None = None):
    from .browser_identity import _require_enabled
    _require_enabled()
    if not path.startswith('/') or '..' in path:
        raise HTTPException(400, 'invalid browser route')
    headers={key:request.headers[key] for key in ('cookie','origin','host','sec-fetch-site','x-csrf-token','idempotency-key','x-backend-observe') if key in request.headers}
    try:
        async with java_connection(timeout=12.0) as client:
            response=await client.request(method or request.method,settings.backend_base_url.rstrip('/')+'/api/browser'+quote(path, safe='/'),
                headers=headers,json=body,params=request.query_params.multi_items())
    except httpx.HTTPError as exc:
        raise HTTPException(503,'Java authority unavailable') from exc
    try: value=response.json()
    except ValueError as exc: raise HTTPException(502,'Java authority invalid') from exc
    if response.status_code>=400:
        detail = value.get('detail') or value.get('message') if isinstance(value, dict) else None
        retry_after = response.headers.get('Retry-After')
        raise HTTPException(response.status_code, detail or 'Java authority rejected request',
                            headers={'Retry-After': retry_after} if response.status_code == 429 and retry_after else None)
    return value
