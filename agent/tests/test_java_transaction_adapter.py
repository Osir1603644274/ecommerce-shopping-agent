import asyncio
import httpx
import pytest
from app.domains.ecommerce import transactions as tx
from app.transaction_agent.capabilities import _issue_transaction_capability


def context(phrase="确认下单"):
    return tx.TransactionContext("server-only-token", "u1", "s1", "t1", 2, "scope1", phrase, True)


@pytest.mark.parametrize("operation", ["preview", "confirm", "reconcile"])
def test_adapter_calls_only_java_command_authority(monkeypatch, operation):
    monkeypatch.setattr(tx.settings, "agent_transaction_enabled", True)
    calls=[]
    async def request(ctx, method, path, **kwargs):
        calls.append((ctx, method, path, kwargs))
        return {"proposal": {"confirmationId": "cfm-abcdefghijkl", "action": "create_order"},
                "pending": False, "outcome": {"action":"create_order", "result":{"id":"order1"}}}
    monkeypatch.setattr(tx, "_request_backend", request)
    with tx._bind_authenticated_transaction_context(context(), _issue_transaction_capability()):
        if operation == "preview":
            result=asyncio.run(tx.preview_order_tool(42,2,"coupon1"))
        elif operation == "confirm":
            result=asyncio.run(tx.execute_confirmed_transaction("create_order","cfm-abcdefghijkl"))
        else:
            result=asyncio.run(tx.confirmation_status_tool("create_order","cfm-abcdefghijkl"))
    assert result.ok
    assert len(calls)==1
    ctx,method,path,kw=calls[0]
    assert method == "POST" and path == "/api/transaction-commands/"+operation
    assert kw["json_body"]["context"] == {"sessionId":"s1","taskId":"t1","taskRevision":2,"candidateScopeId":"scope1"}
    if operation == "confirm":
        assert kw["json_body"]["confirmationId"] == "cfm-abcdefghijkl"
        assert kw["json_body"]["confirmationPhrase"] == "确认下单"


def test_timeout_to_java_never_replays_in_python(monkeypatch):
    monkeypatch.setattr(tx.settings, "agent_transaction_enabled", True)
    calls=[]
    async def request(*args,**kwargs):
        calls.append(args)
        raise httpx.ReadTimeout("lost response")
    monkeypatch.setattr(tx,"_request_backend",request)
    with tx._bind_authenticated_transaction_context(context(), _issue_transaction_capability()):
        result=asyncio.run(tx.execute_confirmed_transaction("create_order","cfm-abcdefghijkl"))
    assert len(calls)==1
    assert not result.ok and result.detail["code"] == "transaction_outcome_unknown"


def test_model_or_nonconfirmation_cannot_execute(monkeypatch):
    monkeypatch.setattr(tx.settings, "agent_transaction_enabled", True)
    async def forbidden(*args,**kwargs):
        raise AssertionError("backend must not be contacted")
    monkeypatch.setattr(tx,"_request_backend",forbidden)
    assert not asyncio.run(tx.execute_confirmed_transaction("create_order","cfm-abcdefghijkl")).ok
    with tx._bind_authenticated_transaction_context(context("帮我看看"), _issue_transaction_capability()):
        result=asyncio.run(tx.execute_confirmed_transaction("create_order","cfm-abcdefghijkl"))
    assert result.detail["code"] == "exact_confirmation_required"


def test_pending_java_receipt_is_not_reported_as_failure(monkeypatch):
    monkeypatch.setattr(tx.settings, "agent_transaction_enabled", True)
    async def request(*args,**kwargs):
        return {"pending":True,"outcome":{"status":"unknown"}}
    monkeypatch.setattr(tx,"_request_backend",request)
    with tx._bind_authenticated_transaction_context(context(), _issue_transaction_capability()):
        result=asyncio.run(tx.confirmation_status_tool("create_order","cfm-abcdefghijkl"))
    assert result.ok and result.detail == {"status":"unknown"}


def test_confirmation_without_preview_does_not_send_confirm(monkeypatch):
    monkeypatch.setattr(tx.settings, "agent_transaction_enabled", True)
    calls=[]
    async def request(*args,**kwargs):
        calls.append(args[2])
        return {}
    monkeypatch.setattr(tx,"_request_backend",request)
    with tx._bind_authenticated_transaction_context(context(), _issue_transaction_capability()):
        result=asyncio.run(tx.execute_confirmed_transaction("create_order"))
    assert not result.ok and result.detail["code"] == "confirmation_missing_or_expired"
    assert calls == ["/api/transaction-commands/current"]
