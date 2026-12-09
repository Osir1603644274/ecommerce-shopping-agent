import hashlib
import json
import asyncio
from functools import wraps

import httpx
import pytest
from fastapi import FastAPI

from app.api import commerce_demo


def async_test(function):
    @wraps(function)
    def run(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))
    return run


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, *, ex=None):
        self.values[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return len(keys)

    async def expire(self, key, _seconds):
        return key in self.values


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture
def app_and_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(commerce_demo, "_client", fake)
    monkeypatch.setattr(commerce_demo.settings, "commerce_demo_enabled", True)
    monkeypatch.setattr(
        commerce_demo.settings, "commerce_demo_payment_simulation_enabled", True
    )
    app = FastAPI()
    app.include_router(commerce_demo.router)
    return app, fake


from contextlib import asynccontextmanager


def install_transport(monkeypatch, handler):
    from app.api import browser_proxy
    @asynccontextmanager
    async def connection(**kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            yield client
    monkeypatch.setattr(commerce_demo, "java_connection", connection)
    monkeypatch.setattr(browser_proxy, "java_connection", connection)


@async_test
async def test_register_is_thin_proxy_and_preserves_httponly_cookie(app_and_redis, monkeypatch):
    app, fake = app_and_redis
    calls=[]
    def handle(request):
        calls.append(request)
        assert request.url.path == '/api/browser/register'
        assert request.headers['origin'] == 'http://testserver'
        assert request.headers['host'] == 'testserver'
        return httpx.Response(200, json={'authenticated': True, 'username': 'demo-user', 'csrfToken': 'csrf'},
            headers={'Set-Cookie':'commerce_demo_session=opaque; Path=/; HttpOnly; SameSite=Lax'})
    install_transport(monkeypatch,handle)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
        response=await client.post('/api/commerce-demo/register',headers={'Origin':'http://testserver'},
                                  json={'username':'demo-user','password':'StrongPassword123!'})
    assert response.status_code == 200 and len(calls) == 1
    assert 'HttpOnly' in response.headers['set-cookie']
    assert set(response.json()) == {'authenticated','username','csrfToken'}
    assert fake.values == {}  # Python never creates or refreshes a browser session.


@async_test
async def test_cookie_authorization_uses_internal_java_identity_and_csrf(app_and_redis, monkeypatch):
    app,_=app_and_redis
    sid='opaque-session'; csrf='csrf-token'
    monkeypatch.setattr(commerce_demo.settings,'browser_authority_base_url','http://trade.internal')
    monkeypatch.setattr(commerce_demo.settings,'browser_service_token','s'*40)
    def handle(request):
        assert request.url.path == '/internal/browser-session/resolve'
        assert request.headers['X-Browser-Service-Token'] == 's'*40
        body = json.loads(request.content)
        assert body['sessionId'] == sid
        if body['csrfToken'] != csrf:
            return httpx.Response(403,json={'detail':'csrf validation failed'})
        return httpx.Response(200,json={'accessToken':'server-only-token','userId':'u1','username':'demo-user',
            'sessionBinding':_digest(sid)})
    install_transport(monkeypatch,handle)
    from fastapi import Request
    async def echo(request: Request):
        token=await commerce_demo.optional_browser_authorization(request,request.headers.get(commerce_demo.CSRF_HEADER))
        return {'resolved':token=='Bearer server-only-token'}
    app.add_api_route('/echo',echo,methods=['POST'])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
        client.cookies.set(commerce_demo.COOKIE_NAME,sid)
        ok=await client.post('/echo',headers={'Origin':'http://testserver',commerce_demo.CSRF_HEADER:csrf})
        denied=await client.post('/echo',headers={'Origin':'http://testserver',commerce_demo.CSRF_HEADER:'wrong'})
        foreign=await client.post('/echo',headers={'Origin':'https://attacker.invalid',commerce_demo.CSRF_HEADER:csrf})
    assert ok.status_code == 200 and ok.json()=={'resolved':True}
    assert denied.status_code == foreign.status_code == 403
    assert 'server-only-token' not in ok.text


@async_test
async def test_me_propagates_java_rejection_without_local_rotation(app_and_redis, monkeypatch):
    app,fake=app_and_redis
    install_transport(monkeypatch,lambda request:httpx.Response(403,json={'detail':'same-origin request required'}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
        response=await client.get('/api/commerce-demo/me',headers={'Origin':'https://attacker.invalid'})
    assert response.status_code == 403 and fake.values == {}


@async_test
async def test_auth_proxy_never_exposes_unexpected_token_fields(app_and_redis, monkeypatch):
    app,_=app_and_redis
    install_transport(monkeypatch,lambda request:httpx.Response(200,json={
        'authenticated':True,'username':'alice','csrfToken':'csrf','accessToken':'secret'}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
        response=await client.get('/api/commerce-demo/me',headers={'Origin':'http://testserver'})
    assert response.status_code == 502 and 'secret' not in response.text


@async_test
async def test_simulator_compatibility_forwards_opaque_session_to_java(app_and_redis, monkeypatch):
    app,_=app_and_redis; csrf='csrf'
    def handle(request):
        assert (request.method,request.url.path)==('POST','/api/browser/payments/payment-1/simulate-success')
        assert request.headers.get('Cookie') == 'commerce_demo_session=opaque'
        assert request.headers.get(commerce_demo.CSRF_HEADER) == csrf
        assert 'Authorization' not in request.headers
        return httpx.Response(200, json={'data': {'id':'payment-1','status':'PAID','orderId':'order-1'}})
    install_transport(monkeypatch,handle)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
        client.cookies.set(commerce_demo.COOKIE_NAME,'opaque')
        response=await client.post('/api/commerce-demo/payments/payment-1/simulate-success',
                                  headers={'Origin':'http://testserver',commerce_demo.CSRF_HEADER:csrf})
    assert response.status_code == 200 and response.json()['data']['status']=='PAID'
