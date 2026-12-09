from uuid import uuid4
import pytest
from app.api import commerce_capabilities as benefits
from .test_commerce_workspace import setup, client, async_test


@pytest.mark.parametrize('action,confirmation',[('cancel','确认取消抢购订单'),('simulate-pay','确认本地模拟支付')])
@async_test
async def test_order_action_needs_session_csrf_and_exact_confirmation(setup,monkeypatch,action,confirmation):
    app,store,login=setup
    app.include_router(benefits.router)
    calls=[]
    async def java(method,path,**kwargs):
        calls.append((method,path,kwargs))
        return {'status':'CANCELLING' if action=='cancel' else 'PAYING'}
    monkeypatch.setattr(benefits.auth,'_java',java)
    oid=str(uuid4());path=f'/api/commerce-demo/workspace/benefits/orders/{oid}/{action}'
    async with client(app) as c:
        assert (await c.post(path,json={'confirmation':confirmation})).status_code==401
        login(c,'alice')
        await c.get('/api/commerce-demo/workspace')
        assert (await c.post(path,json={'confirmation':'yes'})).status_code==400
        csrf=c.headers.pop(benefits.auth.CSRF_HEADER)
        assert (await c.post(path,json={'confirmation':confirmation})).status_code==403
        c.headers[benefits.auth.CSRF_HEADER]=csrf
        assert not calls
        response=await c.post(path,json={'confirmation':confirmation})
        assert response.status_code==200
        assert calls==[('POST',f'/api/flash-sales/orders/{oid}/{action}',{'access_token':'private-alice'})]
        assert response.json()['status'] in ('CANCELLING','PAYING')
