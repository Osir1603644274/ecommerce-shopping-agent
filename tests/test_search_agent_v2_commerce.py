"""Commerce boundary regressions. All model/Java substitutes are confined to tests."""
import asyncio
import copy
import json
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
import httpx
import pytest

from agent.app.api import commerce_demo as auth, commerce_workspace as ws, search_agent_v2 as api
from agent.app.search_agent_v2 import commerce, runtime


def product(n=1):
    return dict(id=f"kuaisearch:{n}", title=f"原始商品{n}", brand="品牌", brand_id="10",
                categories=["百货"], category_ids=["1:10"], price_cents=100,
                price_source="SIMULATED_DEMO_V1")


@pytest.fixture
def trading(monkeypatch):
    monkeypatch.setattr(auth.settings, "commerce_workspace_local_offers_enabled", True)
    monkeypatch.setattr(auth.settings, "commerce_workspace_external_catalog_enabled", True)
    monkeypatch.setattr(commerce, "_identities", lambda products: [
        dict(source="kuaisearch", sourceItemId=p["id"].split(":")[1], rawSha256="a"*64) for p in products])


def test_quotes_replace_old_prices_and_batch_identity_requests(trading, monkeypatch):
    calls = []
    async def java(method, path, *, body):
        calls.append(body)
        return [{**i, "productId": i["sourceItemId"],
                 "offer":{"priceMinor":982700, "kind":"local_simulated", "currency":"CNY",
                          "available":2, "canPurchase":True, "externalCatalogEligible":True}}
                for i in body["identities"]]
    monkeypatch.setattr(auth, "_java", java)
    original = [product(i) for i in range(1, 44)]
    rows = asyncio.run(commerce.enrich(original))
    assert [len(c["identities"]) for c in calls] == [20, 20, 3]
    assert all(c["displayOnly"] for c in calls)
    assert rows[0]["commerce"]["product_id"] == "1"
    assert rows[0]["price_cents"] == 982700 and original[0]["price_cents"] == 100
    assert rows[0]["price_source"] == "local_simulated"


@pytest.mark.parametrize("failure", [False, True])
def test_missing_identity_or_authority_never_falls_back_to_old_price(trading, monkeypatch, failure):
    async def java(*args, **kw):
        if failure: raise HTTPException(503, "offline")
        return []
    monkeypatch.setattr(auth, "_java", java)
    p = asyncio.run(commerce.enrich([product()]))[0]
    assert p["price_cents"] is None and not p["commerce"]["purchasable"]
    assert runtime.filter_product(p, {"budget": {"max_cents": 10000}}, {})[0] == "unknown"


def test_resolver_cannot_substitute_another_source_hash(trading, monkeypatch):
    async def java(*args, **kw):
        return [dict(source="kuaisearch", sourceItemId="1", rawSha256="b"*64, productId="12")]
    monkeypatch.setattr(auth, "_java", java)
    with pytest.raises(ValueError, match="provenance"):
        asyncio.run(commerce.enrich([product()]))


def test_batch_quotes_avoid_individual_purchase_views(trading, monkeypatch):
    async def java(method,path,*,body):
        assert body['includeOffers'] is True
        return [{**i,'productId':i['sourceItemId'],'offer':{
            'priceMinor':1600,'currency':'CNY','kind':'local_simulated','available':3,
            'canPurchase':True,'externalCatalogEligible':True}} for i in body['identities']]
    async def forbidden(*args):raise AssertionError('unexpected individual quote')
    monkeypatch.setattr(auth,'_java',java);monkeypatch.setattr(ws,'_card',forbidden)
    rows=asyncio.run(commerce.enrich([product()]))
    assert rows[0]['price_cents']==1600 and rows[0]['commerce']['purchasable']


def test_display_offer_missing_never_reads_purchase_view(trading, monkeypatch):
    async def java(method,path,*,body):
        return [{**i, "productId":i["sourceItemId"]} for i in body["identities"]]
    async def forbidden(*args): raise AssertionError("display queried a purchase view")
    monkeypatch.setattr(auth,"_java",java)
    monkeypatch.setattr(ws,"_card",forbidden)
    row=asyncio.run(commerce.enrich([product()]))[0]
    assert row["price_cents"] is None and not row["commerce"]["purchasable"]


def test_cold_display_quote_retries_same_native_identity(trading, monkeypatch):
    calls = []
    identity = dict(source="kuaisearch", sourceItemId="57716", rawSha256="a"*64)
    monkeypatch.setattr(commerce, "_identities", lambda rows: [identity])
    async def java(method, path, *, body):
        calls.append(body)
        if len(calls)==1: raise HTTPException(503, "fill pending")
        return [{**identity, "productId":"57716", "offer":{
            "priceMinor":1234, "currency":"CNY", "kind":"local_simulated", "available":1,
            "canPurchase":True, "externalCatalogEligible":True}}]
    monkeypatch.setattr(auth, "_java", java)
    row, = asyncio.run(commerce.enrich([{**product(), "id":"57716"}]))
    assert calls == [{"identities":[identity],"includeOffers":True,"displayOnly":True,"nativeKeys":True}]*2
    assert row["id"]=="57716" and row["commerce"]["product_id"]=="57716"
    assert row["price_cents"]==1234 and row["commerce"]["purchasable"]


def test_archived_ids_are_upgraded_without_rewriting_user_text():
    from agent.app.search_agent_v2.item_ids import upgrade_ids
    old = "kuaisearch:57716"
    state = {"evidence":{old:{"id":old}}, "shown":[old], "_recall_pool":{"ids":[old]},
             "history":[{"role":"user","content":old}]}
    upgraded = upgrade_ids(state)
    assert upgraded["evidence"] == {"57716":{"id":"57716"}}
    assert upgraded["shown"] == upgraded["_recall_pool"]["ids"] == ["57716"]
    assert upgraded["history"] == state["history"] and old in state["evidence"]


def test_budget_filter_receives_current_quotes_before_ranking(monkeypatch):
    seen = []
    class Catalog:
        def get(self, ids): return [product()]
        def resolve(self, constraints): return {}
        def close(self): pass
    class Phases:
        async def run(self, kind, payload):
            seen.append(payload["tool"])
            assert payload["tool"] == "recall"  # Over-budget product must never reach rerankers.
            return dict(routes={"bm25": ["kuaisearch:1"], "dpr": []}, identity={})
    async def quote(products): return [{**p, "price_cents": 982700} for p in products]
    monkeypatch.setattr(runtime, "Catalog", Catalog); monkeypatch.setattr(runtime, "enrich", quote)
    rows, _, trace = asyncio.run(runtime.search(Phases(), "商品", {"budget": {"max_cents": 10000}}, [], None))
    assert not rows and trace["counts"]["conflicts"] == 1 and seen == ["recall"]


class Redis:
    def __init__(self): self.values = {}
    async def get(self, key): return self.values.get(key)
    async def expire(self, *args): return True
    async def set(self, key, value, **kw):
        if kw.get("nx") and key in self.values: return False
        self.values[key] = value; return True
    async def delete(self, *keys):
        for key in keys: self.values.pop(key, None)
        return len(keys)
    async def eval(self, script, n, *args):
        if script == ws._SAVE_OWNED:
            lock, key, token, value, ttl = args
            if self.values.get(lock) != token: return 0
            self.values[key] = value; return 1
        key, token = args
        if self.values.get(key) == token: return await self.delete(key)
        return 0


@pytest.fixture
def java_browser(monkeypatch):
    """Exercise the compatibility proxy and HTTP contract without reaching a local Java instance."""
    from agent.app.api import browser_proxy
    sessions, checkouts, replies, calls = {}, {}, {}, []

    def handle(request):
        path = request.url.path.removeprefix("/api/browser")
        call = (request.method, path)
        calls.append((call, json.loads(request.content) if request.content else None))
        # Use the forwarded browser cookie and CSRF header, including after login rotation.
        cookie = SimpleCookie(request.headers.get("cookie", ""))
        sid = cookie[auth.COOKIE_NAME].value
        assert request.headers[auth.CSRF_HEADER] == "csrf-" + sessions[sid]
        if call in replies:
            status, body = replies[call]
        else:
            assert call == ("GET", "/transactions/current"), call
            status, body = 200, {"checkout": checkouts.get(sessions[sid])}
        return httpx.Response(status, json=body)

    @asynccontextmanager
    async def connection(**kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            yield http

    monkeypatch.setattr(browser_proxy, "java_connection", connection)
    return SimpleNamespace(sessions=sessions, checkouts=checkouts, replies=replies, calls=calls)


@pytest.fixture
def boundary(trading, monkeypatch, tmp_path, java_browser):
    monkeypatch.setattr(api, "DATA", tmp_path)
    store = Redis()
    monkeypatch.setattr(auth, "_client", store)
    monkeypatch.setattr(auth.settings, "commerce_demo_enabled", True)
    monkeypatch.setattr(auth.settings, "commerce_workspace_epoch", "test-v2")
    from agent.app import workspace_archive
    monkeypatch.setattr(workspace_archive, "get_archive", lambda: SimpleNamespace(record=lambda *args: None))
    app = FastAPI(); app.include_router(ws.router); app.include_router(api.router)
    async def fresh(): return dict(taskId="test-task", status="idle", jobId=None, events=[], result=None, replayId=None)
    monkeypatch.setattr(api, "fresh", fresh)
    async def selected(docid):
        return {**product(int(docid)), "id":docid, "price_cents": 12345, "price_source": "local_simulated",
                "commerce": dict(product_id="1", purchasable=True, available=2,
                                 currency="CNY", raw_sha256="a"*64, catalog_eligible=True)}
    monkeypatch.setattr(commerce, "selected_product", selected)
    monkeypatch.setattr(auth.settings, "web_query_intake_path", str(tmp_path / "queries.sqlite3"))
    sessions = java_browser.sessions
    async def resolve_session(sid, csrf=None):
        if sid not in sessions:
            raise HTTPException(401)
        user = sessions[sid]
        if csrf != "csrf-" + user:
            raise HTTPException(403)
        return dict(accessToken="secret-" + user, userId=user, username=user, sessionBinding=auth._digest(sid))
    monkeypatch.setattr(auth, "_load_session", resolve_session)
    def login(c, user):
        sid = "sid-" + user
        sessions[sid] = user
        c.cookies.set(auth.COOKIE_NAME, sid); c.headers[auth.CSRF_HEADER] = "csrf-"+user
    return app, store, login


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                             headers={"Sec-Fetch-Site": "same-origin"})


async def seed(c, store, user=None):
    r = await c.get("/api/commerce-demo/workspace"); assert r.status_code == 200, r.text
    if not user: c.headers[auth.CSRF_HEADER] = r.json()["csrfToken"]
    key = next(k for k in store.values if k.endswith(":user:"+auth._digest(user) if user else ":guest"))
    state = dict(taskId="test-task", jobId="a"*32, status="completed", events=[], replayId=None,
                 result={"products": [product()], "trace": [], "commerce_mode": "local_offers_v1"})
    store.values[key+":search-agent-v2"] = json.dumps(state)
    return key, dict(taskId="test-task", jobId="a"*32, docid="kuaisearch:1", quantity=1,
                     conversationId=r.json()["conversationId"])


def test_selection_checks_latest_batch_and_does_not_accept_trading_id(boundary):
    app, store, _ = boundary
    async def run():
        async with client(app) as c:
            _, body = await seed(c, store)
            for changed in ({"docid": "kuaisearch:2"}, {"jobId": "b"*32}, {"conversationId": "b"*32}):
                assert (await c.post("/api/commerce-demo/search-agent-v2/selection", json={**body, **changed})).status_code == 409
            assert (await c.post("/api/commerce-demo/search-agent-v2/selection", json={**body, "productId": "123"})).status_code == 422
            r = await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)
            assert r.status_code == 200, r.text
            assert r.json()["selection"]["product"]["id"] == "1"
            assert r.json()["selection"]["product"]["priceMinor"] == 12345
            assert "selectionId" not in r.text and "secret-" not in r.text
    asyncio.run(run())


def test_guest_login_adopts_v2_selection_once_then_blocks_other_account(boundary):
    app, store, login = boundary
    async def run():
        async with client(app) as c:
            guest_key, body = await seed(c, store)
            assert (await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)).status_code == 200
            login(c, "alice")
            r = await c.get("/api/commerce-demo/workspace")
            assert r.status_code == 200 and r.json()["selection"]
            user_key = next(k for k in store.values if k.endswith(":user:"+auth._digest("alice")))
            assert guest_key+":search-agent-v2" not in store.values
            assert json.loads(store.values[user_key])["selectionSource"]["key"] == user_key+":search-agent-v2"
            assert (await c.get("/api/commerce-demo/search-agent-v2/state")).json()["jobId"] == body["jobId"]
            login(c, "bob")
            bob = await c.get("/api/commerce-demo/workspace")
            assert bob.status_code == 200 and bob.json()["selection"] is None
            assert (await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)).status_code == 409
    asyncio.run(run())


def test_reset_and_search_preserve_unresolved_command(boundary, java_browser):
    app, store, login = boundary
    async def run():
        async with client(app) as c:
            login(c, "alice")
            await seed(c, store, "alice")
            current = ("GET", "/transactions/current")
            java_browser.checkouts["alice"] = {"pending": True}
            before = copy.deepcopy(store.values)
            assert (await c.post("/api/commerce-demo/search-agent-v2/reset")).status_code == 409
            assert (await c.post("/api/commerce-demo/search-agent-v2/turn", json={"message": "水杯", "request_id": "x"*16})).status_code == 409
            assert store.values == before
            assert [route for route, _ in java_browser.calls] == [current, current]
    asyncio.run(run())


def test_stale_selection_and_revoked_session_cannot_start_preview(boundary, java_browser):
    app, store, login = boundary

    async def run():
        async with client(app) as c:
            login(c, "alice")
            key, body = await seed(c, store, "alice")
            state = json.loads(store.values[key + ":search-agent-v2"])
            state["jobId"] = "b" * 32
            store.values[key + ":search-agent-v2"] = json.dumps(state)
            stale = await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)
            assert stale.status_code == 409 and "候选批次" in stale.json()["detail"]
            assert json.loads(store.values[key])["selection"] is None
            del java_browser.sessions["sid-alice"]
            preview = await c.post("/api/commerce-demo/workspace/preview", json={"productId": "1", "quantity": 1})
            assert preview.status_code == 401
            assert [route for route, _ in java_browser.calls] == [("GET", "/transactions/current")]
    asyncio.run(run())


def test_selection_rechecks_stock(boundary, monkeypatch):
    app, store, _ = boundary
    async def selected(docid): return {**product(), "commerce": dict(purchasable=False, reason="库存不足")}
    monkeypatch.setattr(commerce, "selected_product", selected)
    async def run():
        async with client(app) as c:
            _, body = await seed(c, store)
            r = await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)
            assert r.status_code == 409 and "库存不足" in r.text
    asyncio.run(run())


def test_fresh_price_above_budget_cannot_be_selected(boundary):
    app,store,_=boundary
    async def run():
        async with client(app) as c:
            key,body=await seed(c,store)
            saved=json.loads(store.values[key+':search-agent-v2'])
            saved['result'].setdefault('state',{})['constraints']={'budget':{'max_cents':10000}}
            store.values[key+':search-agent-v2']=json.dumps(saved)
            response=await c.post('/api/commerce-demo/search-agent-v2/selection',json=body)
            assert response.status_code==409 and '需求冲突' in response.text
    asyncio.run(run())


def test_read_only_rollback_can_reconcile_but_cannot_confirm_new_write(monkeypatch):
    from agent.app.transaction_agent import runtime as transaction
    from agent.app.schemas import ToolTrace
    monkeypatch.setattr(transaction.settings, "agent_transaction_enabled", False)
    async def authenticate(value): return SimpleNamespace(user_id="own-user", roles=(), access_token="private")
    async def status(action, confirmation):
        return ToolTrace(tool="transaction_status", ok=True, detail={"status": "unknown"})
    monkeypatch.setattr(transaction, "_authenticate", authenticate)
    monkeypatch.setattr(transaction, "confirmation_status_tool", status)
    async def run():
        with transaction.bind_transaction_request(authorization="Bearer private", session_id="own-engine",
                task_id="own-task", task_revision=0, candidate_scope_id="own-selection",
                user_message="确认下单", browser_confirmation=True):
            recovered = await transaction.dispatch_confirmation_status("create_order", "cfm-abcdefghijkl")
            assert recovered.ok
            blocked = await transaction.dispatch_confirmed_handoff("create_order", "cfm-abcdefghijkl")
            assert not blocked.ok and blocked.detail["code"] == "transaction_agent_disabled"
    asyncio.run(run())


def test_selection_and_reset_serialize_on_parent_lock(boundary, monkeypatch):
    app, store, _ = boundary
    original = commerce.selected_product
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow(docid):
            entered.set(); await release.wait(); return await original(docid)
        monkeypatch.setattr(commerce, "selected_product", slow)
        async with client(app) as c:
            key, body = await seed(c, store)
            selecting = asyncio.create_task(c.post("/api/commerce-demo/search-agent-v2/selection", json=body))
            await entered.wait()
            assert (await c.post("/api/commerce-demo/search-agent-v2/reset")).status_code == 409
            release.set(); assert (await selecting).status_code == 200
            assert (await c.post("/api/commerce-demo/search-agent-v2/reset")).status_code == 200
            assert json.loads(store.values[key])["selection"] is None
            assert (await c.post("/api/commerce-demo/search-agent-v2/selection", json=body)).status_code == 409
    asyncio.run(run())


def test_stale_first_confirmation_does_not_mark_command_pending(boundary, java_browser):
    app, store, login = boundary

    async def run():
        async with client(app) as c:
            login(c, "alice")
            await seed(c, store, "alice")
            before = copy.deepcopy(store.values)
            route = ("POST", "/transactions/confirm")
            java_browser.replies[route] = (409, {"detail": "确认卡已更新，请重新核对"})
            body = {"confirmationId": "cfm-abcdefghijkl"}
            response = await c.post("/api/commerce-demo/workspace/confirm", json=body)
            assert response.status_code == 409 and "确认卡已更新" in response.json()["detail"]
            assert java_browser.calls == [(route, body)]
            assert store.values == before
    asyncio.run(run())


def test_old_read_only_simulation_is_not_republished_as_current_quote(trading):
    old = dict(result=dict(products=[product()], state={"evidence":{"kuaisearch:1":product()}}, trace=[]))
    shown = api.public(old)
    assert shown["notice"] and shown["result"]["products"] == []
    assert old["result"]["products"][0]["price_cents"] == 100


def test_empty_guest_mode_does_not_overwrite_existing_user_search(boundary):
    app, store, login = boundary
    async def run():
        async with client(app) as owner:
            login(owner,"alice"); user_key, _ = await seed(owner,store,"alice")
            before = store.values[user_key+":search-agent-v2"]
        async with client(app) as returning:
            await returning.get("/api/commerce-demo/workspace")
            guest_key = next(k for k in store.values if k.endswith(":guest"))
            store.values[guest_key+":search-agent-v2"] = json.dumps(dict(status="idle",result=None))
            login(returning,"alice")
            assert (await returning.get("/api/commerce-demo/workspace")).status_code==200
            assert store.values[user_key+":search-agent-v2"] == before
    asyncio.run(run())


def test_native_quote_rejects_mismatched_trading_id(trading, monkeypatch):
    async def java(*args, **kw):
        return [dict(source="kuaisearch", sourceItemId="1", rawSha256="a"*64, productId="17",
                     offer=dict(priceMinor=1234,kind="local_simulated",currency="CNY",available=1,
                                canPurchase=True,externalCatalogEligible=True))]
    monkeypatch.setattr(auth,"_java",java)
    with pytest.raises(ValueError, match="provenance"):
        asyncio.run(commerce.enrich([product()]))


def test_definite_first_rejection_is_returned_without_unknown_pending(boundary, java_browser):
    app, store, login = boundary

    async def run():
        async with client(app) as c:
            login(c, "alice")
            await seed(c, store, "alice")
            route = ("POST", "/transactions/confirm")
            body = {"confirmationId": "cfm-abcdefghijkl"}
            checkout = {"proposal": body, "pending": False,
                        "outcome": {"status": "rejected", "message": "交易请求已拒绝"}}
            java_browser.replies[route] = (200, checkout)
            response = await c.post("/api/commerce-demo/workspace/confirm", json=body)
            assert response.status_code == 200 and response.json()["checkout"] == checkout
            assert java_browser.calls == [(route, body)]
    asyncio.run(run())
