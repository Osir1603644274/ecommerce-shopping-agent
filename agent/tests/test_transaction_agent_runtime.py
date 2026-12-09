"""Python dispatcher boundaries. Command/state/recovery tests moved to Java
browsercommerce/TransactionCommandServiceTests and TransactionCommandStoreRedisIT.
The original suite is retained in the dated migration backup.
"""
import asyncio
from app.domains.ecommerce import transactions
from app.domains.ecommerce.transactions import TransactionContext
from app.schemas import ToolTrace
from app.settings import settings
from app.transaction_agent import runtime


def test_server_authenticated_dispatch_mints_private_capability_only_for_operation(monkeypatch):
    monkeypatch.setattr(settings, "agent_transaction_enabled", True)

    async def authenticate(_authorization):
        return runtime._AuthenticatedOwner(
            user_id="user-1", roles=("USER",), access_token="signed-access-token"
        )

    async def preview(product_id, quantity, user_coupon_id):
        required = transactions._require_context("preview_order")
        assert isinstance(required, TransactionContext)
        assert required.owner_user_id == "user-1"
        assert (product_id, quantity, user_coupon_id) == (1001, 1, None)
        return ToolTrace(tool="preview_order", ok=True, detail={"status": "confirmation_required"})

    monkeypatch.setattr(runtime, "_authenticate", authenticate)
    monkeypatch.setattr(runtime, "preview_order_tool", preview)

    with runtime.bind_transaction_request(
        authorization="Bearer signed-access-token",
        session_id="session-1",
        task_id="task-1",
        task_revision=7,
        candidate_scope_id="scope-1",
        user_message="订单预览",
    ):
        trace = asyncio.run(runtime.dispatch_order_preview(1001, 1, None))

    assert trace.ok is True
    assert isinstance(transactions._require_context("preview_order"), ToolTrace)

