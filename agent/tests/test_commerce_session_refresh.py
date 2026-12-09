"""Session rotation now belongs to Java BrowserSessionServiceTests.
These tests cover the Python-to-Java identity adapter, not a duplicate state machine.
"""
import json
import httpx
import pytest
from fastapi import HTTPException
from app.api import commerce_demo as auth
from tests.test_commerce_demo_api import async_test, install_transport


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(auth.settings,'commerce_demo_enabled',True)
    monkeypatch.setattr(auth.settings,'browser_authority_base_url','http://trade.internal')
    monkeypatch.setattr(auth.settings,'browser_service_token','internal-secret-'+'s'*32)


@pytest.mark.parametrize('status',[401,403,503])
@async_test
async def test_java_session_rejection_is_not_retried(configured,monkeypatch,status):
    calls=[]
    def handle(request):
        calls.append(request)
        return httpx.Response(status,json={'detail':'authentication expired'})
    install_transport(monkeypatch,handle)
    with pytest.raises(HTTPException) as exc: await auth._load_session('opaque-session')
    assert exc.value.status_code == status and len(calls)==1


@async_test
async def test_missing_internal_authority_fails_closed(configured,monkeypatch):
    monkeypatch.setattr(auth.settings,'browser_service_token','')
    install_transport(monkeypatch,lambda request:pytest.fail('must not call without internal secret'))
    with pytest.raises(HTTPException) as exc: await auth._load_session('opaque-session')
    assert exc.value.status_code == 503


@pytest.mark.parametrize('change',[{'sessionBinding':'another-cookie'},{'refreshToken':'must-not-be-returned'},{'accessToken':None}])
@async_test
async def test_invalid_or_wrong_cookie_identity_envelope_rejected(configured,monkeypatch,change):
    value={'accessToken':'server-only','userId':'u1','username':'alice','sessionBinding':auth._digest('opaque-session')}
    value.update(change)
    install_transport(monkeypatch,lambda request:httpx.Response(200,json=value))
    with pytest.raises(HTTPException) as exc: await auth._load_session('opaque-session')
    assert exc.value.status_code == 502


@async_test
async def test_transport_failure_has_no_refresh_or_replay(configured,monkeypatch):
    calls=[]
    def handle(request):
        calls.append(request)
        raise httpx.ReadTimeout('isolated lost introspection response')
    install_transport(monkeypatch,handle)
    with pytest.raises(HTTPException) as exc: await auth._load_session('opaque-session')
    assert exc.value.status_code == 503 and len(calls)==1
