from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError

from ...schemas import ToolTrace
from ...settings import settings
from ...transaction_agent.capabilities import (
    _CapabilityDispatcher,
    _bind_transaction_capability,
    _current_transaction_capability,
)
logger = logging.getLogger(__name__)

# A Python bearer/header parser is not an authenticated identity provider.
# Transaction Agent writes remain deliberately unavailable until a trusted
# provider is wired in a later batch.
TRANSACTION_AUTH_PROVIDER_UNAVAILABLE = "transaction_auth_provider_unavailable"

TransactionAction = Literal["create_order", "cancel_order", "create_payment", "create_refund"]
_CONFIRMATION_PHRASES: dict[TransactionAction, frozenset[str]] = {
    "create_refund": frozenset({"确认申请退款"}),
    "create_order": frozenset({"确认下单", "我确认下单", "确认创建订单"}),
    "cancel_order": frozenset({"确认取消订单", "我确认取消订单"}),
    "create_payment": frozenset({"确认发起支付", "我确认发起支付", "确认支付"}),
}
_ACTION_TOOL: dict[TransactionAction, str] = {
    "create_refund": "create_refund",
    "create_order": "create_order",
    "cancel_order": "cancel_order",
    "create_payment": "create_payment",
}
_ACTION_LABEL: dict[TransactionAction, str] = {
    "create_refund": "申请退款",
    "create_order": "创建订单",
    "cancel_order": "取消订单",
    "create_payment": "发起支付",
}
_TRAILING_PUNCTUATION = re.compile(r"[。！!]+$")
_ORDER_UUID = re.compile(
    r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}(?![0-9A-Fa-f])"
)
_ORDER_NUMBER = re.compile(r"(?<![A-Za-z0-9])O\d{14}[A-Za-z0-9]{12}(?![A-Za-z0-9])", re.I)
_ORDER_STATUS_CUES = ("状态", "进度", "到哪", "怎么样", "查订单", "查询订单", "查看订单")


@dataclass(frozen=True, slots=True)
class TransactionContext:
    """Per-request authority that is never placed in prompts or tool arguments."""

    access_token: str = field(repr=False)
    owner_user_id: str
    session_id: str
    task_id: str | None
    task_revision: int | None
    candidate_scope_id: str | None
    user_message: str
    browser_confirmation: bool = False

    @property
    def credential_fingerprint(self) -> str:
        if self.browser_confirmation:
            # Only the authenticated, server-only browser dispatcher sets this.
            # JWT rotation must not orphan an owner's immutable recovery command.
            binding = json.dumps(["browser-confirmation-v1", self.owner_user_id, self.session_id])
            return hashlib.sha256(binding.encode("utf-8")).hexdigest()
        return hashlib.sha256(self.access_token.encode("utf-8")).hexdigest()


_transaction_context: ContextVar[TransactionContext | None] = ContextVar(
    "transaction_context",
    default=None,
)
class TransactionProposal(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: int = 1
    confirmation_id: str = Field(alias="confirmationId")
    action: TransactionAction
    owner_user_id: str = Field(alias="ownerUserId")
    session_id: str = Field(alias="sessionId")
    task_id: str | None = Field(default=None, alias="taskId")
    task_revision: int | None = Field(default=None, alias="taskRevision")
    candidate_scope_id: str | None = Field(default=None, alias="candidateScopeId")
    credential_fingerprint: str = Field(alias="credentialFingerprint")
    payload: dict[str, Any]
    preview: dict[str, Any]
    idempotency_key: str | None = Field(default=None, alias="idempotencyKey")
    command_digest: str = Field(alias="commandDigest")
    created_at: datetime = Field(alias="createdAt")
    expires_at: datetime = Field(alias="expiresAt")
    confirmed_at: datetime | None = Field(default=None, alias="confirmedAt")
    execution_expires_at: datetime | None = Field(
        default=None, alias="executionExpiresAt"
    )


class ConfirmationStoreUnavailable(RuntimeError):
    pass


class TransactionOutcomeUnknown(RuntimeError):
    """The write may have committed but its authoritative query is unavailable."""

    pass


@contextmanager
def bind_transaction_context(
    *,
    authorization: str | None,
    session_id: str | None,
    task_id: str | None,
    user_message: str,
) -> Iterator[TransactionContext | None]:
    """Compatibility scope that never authenticates raw request values.

    ``authorization``, ``session_id`` and ``task_id`` are intentionally ignored:
    none can mint transaction authority.  Keeping this no-op context manager
    avoids changing chat call sites while guaranteeing fail-closed tools.
    """

    context: TransactionContext | None = None
    reset_token = _transaction_context.set(context)
    try:
        yield context
    finally:
        _transaction_context.reset(reset_token)


@contextmanager
def _bind_authenticated_transaction_context(
    context: TransactionContext,
    capability: object,
) -> Iterator[TransactionContext]:
    """Bind a backend-authenticated owner under a private Transaction capability."""

    with _bind_transaction_capability(capability):
        reset_token = _transaction_context.set(context)
        try:
            yield context
        finally:
            _transaction_context.reset(reset_token)


def explicit_confirmation_action(message: str) -> TransactionAction | None:
    normalized = _TRAILING_PUNCTUATION.sub("", " ".join(message.strip().split()))
    for action, phrases in _CONFIRMATION_PHRASES.items():
        if normalized in phrases:
            return action
    return None


def is_order_status_query(message: str) -> bool:
    """Recognise an explicit read-only order-status request.

    Identity and ownership are deliberately not inferred here; the authenticated
    Java endpoint remains authoritative for both.
    """

    normalized = " ".join(message.strip().split())
    return "订单" in normalized and any(cue in normalized for cue in _ORDER_STATUS_CUES)


def extract_order_reference(message: str) -> str | None:
    """Return a strict UUID/order number from an order-status request."""

    for pattern in (_ORDER_UUID, _ORDER_NUMBER):
        match = pattern.search(message)
        if match is not None:
            return match.group(0)
    return None


def _finish(start: float, trace: ToolTrace) -> ToolTrace:
    return trace.model_copy(
        update={"duration_ms": round((time.perf_counter() - start) * 1000, 2)}
    )


def _error(tool: str, code: str, message: str) -> ToolTrace:
    return ToolTrace(
        tool=tool,
        ok=False,
        detail={"code": code, "message": message},
    )


def _require_context(
    tool: str,
    *,
    require_transaction_enabled: bool = True,
) -> TransactionContext | ToolTrace:
    capability = _current_transaction_capability()
    context = _transaction_context.get()
    if (
        context is None
        or capability is None
        or not _CapabilityDispatcher.allowed(tool, capability)
    ):
        # This must stay before every feature/context/Redis/backend branch.  A
        # raw Authorization header is not proof of a server-authenticated owner.
        return _error(
            tool,
            TRANSACTION_AUTH_PROVIDER_UNAVAILABLE,
            "交易操作需要可信认证 provider；未执行预览或写入。",
        )
    if require_transaction_enabled and not settings.agent_transaction_enabled:
        return _error(
            tool,
            "transaction_agent_disabled",
            "TransactionAgent 当前未启用，未执行预览或写入。",
        )
    return context


def _backend_headers(context: TransactionContext) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {context.access_token}",
        "X-Request-Id": f"agent-{secrets.token_hex(8)}",
    }


def _safe_backend_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return "交易后端返回了无法解析的错误。"
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, str) or not message.strip():
        return "交易后端拒绝了本次请求。"
    return message.strip()[:300]


async def _request_backend(
    context: TransactionContext,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    headers = _backend_headers(context)
    from ...backend_observer import observer_headers, observe_response, begin_call
    headers.update(observer_headers())
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    timing = begin_call(json_body)
    try:
        from ...java_http import java_connection
        async with java_connection(timeout=12.0) as client:
            response = await client.request(
                method,
                f"{settings.backend_base_url}{path}",
                headers=headers,
                json=json_body,
            )
    except httpx.HTTPError:
        observe_response(None, method, path, timing)
        raise
    observe_response(response, method, path, timing)
    if response.is_error:
        raise BackendTransactionError(
            response.status_code,
            _safe_backend_message(response),
        )
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise BackendTransactionError(
            502,
            "交易后端响应缺少结构化 data。",
        )
    return data


class BackendTransactionError(RuntimeError):
    def __init__(self, status_code: int, safe_message: str):
        super().__init__(safe_message)
        self.status_code = status_code
        self.safe_message = safe_message

    @property
    def retryable(self) -> bool:
        return self.status_code >= 500


async def query_order_status_tool(order_reference: str) -> ToolTrace:
    """Read one authenticated owner's order from the Java authority."""

    start = time.perf_counter()
    tool = "query_order_status"
    required = _require_context(tool, require_transaction_enabled=False)
    if isinstance(required, ToolTrace):
        return _finish(start, required)
    reference = order_reference.strip()
    if not (_ORDER_UUID.fullmatch(reference) or _ORDER_NUMBER.fullmatch(reference)):
        return _finish(
            start,
            _error(tool, "invalid_order_reference", "请提供完整的订单 ID 或订单号。"),
        )
    try:
        order = await _request_backend(required, "GET", f"/api/orders/{reference}")
        return _finish(
            start,
            ToolTrace(tool=tool, ok=True, detail={"order": order}),
        )
    except BackendTransactionError as exc:
        if exc.status_code in {403, 404}:
            return _finish(
                start,
                _error(
                    tool,
                    "order_not_found_or_forbidden",
                    "订单不存在或你无权查看该订单。",
                ),
            )
        if exc.status_code in {401}:
            return _finish(
                start,
                _error(tool, "transaction_auth_rejected", "交易身份验证失败。"),
            )
        return _finish(
            start,
            _error(tool, "transaction_backend_unavailable", exc.safe_message),
        )
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("Order status unavailable: %s", type(exc).__name__)
        return _finish(
            start,
            _error(tool, "transaction_backend_unavailable", "交易后端暂时不可用。"),
        )



async def clear_transaction_confirmations(session_id: str) -> None:
    """No local command store. A new task changes scope; Java retains recovery evidence."""
    return None


def _command_context(context: TransactionContext) -> dict[str, Any]:
    return {"sessionId": context.session_id, "taskId": context.task_id,
            "taskRevision": context.task_revision, "candidateScopeId": context.candidate_scope_id}


async def _command_call(context: TransactionContext, operation: str, **fields) -> dict[str, Any]:
    return await _request_backend(context, "POST", "/api/transaction-commands/" + operation,
                                  json_body={"context": _command_context(context), **fields})


async def _preview(tool: str, operation: str, body: dict[str, Any]) -> ToolTrace:
    required = _require_context(tool)
    if isinstance(required, ToolTrace):
        return required
    try:
        checkout = await _command_call(required, operation, input=body)
        return ToolTrace(tool=tool, ok=True, detail=checkout["proposal"])
    except BackendTransactionError as exc:
        return _error(tool, "order_preview_rejected", exc.safe_message)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return _error(tool, "transaction_backend_unavailable", "交易服务暂时不可用，请刷新确认卡。")


async def preview_order_tool(product_id: int, quantity: int, user_coupon_id: str | None = None) -> ToolTrace:
    context = _transaction_context.get()
    return await _preview("preview_order", "preview", {"productId": product_id, "quantity": quantity,
        "userCouponId": user_coupon_id, "cartCheckout": bool(context and context.browser_confirmation and settings.commerce_workspace_cart_enabled)})


async def preview_payment_tool(order_id: str) -> ToolTrace:
    return await _preview("preview_payment", "payment-preview", {"orderId": order_id})


async def preview_cancel_order_tool(order_id: str) -> ToolTrace:
    return await _preview("preview_cancel_order", "cancel-preview", {"orderId": order_id})


async def preview_refund_tool(order_id: str, items: list[dict], reason: str) -> ToolTrace:
    required = _require_context("preview_refund")
    if isinstance(required, ToolTrace):
        return required
    if not required.browser_confirmation:
        return _error("preview_refund", "browser_confirmation_required", "请在本人订单中选择退款明细并确认。")
    return await _preview("preview_refund", "refund-preview", {"orderId": order_id, "items": items, "reason": reason})


def _outcome(tool: str, checkout: dict[str, Any]) -> ToolTrace:
    outcome = checkout.get("outcome")
    if checkout.get("pending"):
        return _error(tool, "transaction_outcome_unknown", "交易结果待确认；Java 已保留原命令，请只读回查。")
    if isinstance(outcome, dict):
        if outcome.get("status") == "rejected":
            return _error(tool, "transaction_rejected", outcome.get("message", "交易被拒绝。"))
        return ToolTrace(tool=tool, ok=True, detail=outcome)
    return ToolTrace(tool=tool, ok=True, detail={"status": "awaiting_confirmation"})


async def execute_confirmed_transaction(expected_action: TransactionAction | None = None,
                                        confirmation_id: str | None = None) -> ToolTrace:
    tool = expected_action or "create_order"
    context = _require_context(tool)
    if isinstance(context, ToolTrace):
        return context
    if explicit_confirmation_action(context.user_message) != expected_action:
        return _error(tool, "exact_confirmation_required", "确认短语与待执行交易不一致，未执行写入。")
    try:
        if confirmation_id is None:
            current = await _command_call(context, "current")
            proposal = current.get("proposal") or {}
            if proposal.get("action") != expected_action:
                return _error(tool, "confirmation_missing_or_expired", "交易预览不存在或已更新。")
            confirmation_id = proposal.get("confirmationId")
        # Exactly one Java confirmation call. Java alone owns all command replay/recovery.
        phrase = {"create_order": "确认下单", "create_payment": "确认发起支付",
                  "cancel_order": "确认取消订单", "create_refund": "确认申请退款"}[expected_action]
        checkout = await _command_call(context, "confirm", confirmationId=confirmation_id, confirmationPhrase=phrase)
        return _outcome(tool, checkout)
    except BackendTransactionError as exc:
        return _error(tool, "transaction_outcome_unknown" if exc.retryable else "confirmation_mismatch", exc.safe_message)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return _error(tool, "transaction_outcome_unknown", "确认回执暂未收到；请使用原确认编号回查。")


async def confirmation_status_tool(action: TransactionAction, confirmation_id: str) -> ToolTrace:
    context = _require_context("query_order_status", require_transaction_enabled=False)
    if isinstance(context, ToolTrace):
        return context
    try:
        checkout = await _command_call(context, "reconcile", confirmationId=confirmation_id)
        if checkout.get("pending"):
            return ToolTrace(tool="transaction_status", ok=True, detail={"status": "unknown"})
        return _outcome("transaction_status", checkout)
    except BackendTransactionError as exc:
        return _error("transaction_status", "confirmation_mismatch", exc.safe_message)
    except (httpx.HTTPError, ValueError, TypeError):
        return ToolTrace(tool="transaction_status", ok=True, detail={"status": "unknown"})


async def create_order_tool() -> ToolTrace:
    return await execute_confirmed_transaction("create_order")


async def cancel_order_tool() -> ToolTrace:
    return await execute_confirmed_transaction("cancel_order")


async def create_payment_tool() -> ToolTrace:
    return await execute_confirmed_transaction("create_payment")


def render_transaction_result(trace: ToolTrace) -> str:
    if not isinstance(trace.detail, dict):
        return "交易操作未完成。"
    if not trace.ok:
        return str(trace.detail.get("message", "交易操作未完成。"))
    result = trace.detail.get("result", {})
    action = trace.detail.get("action")
    if action == "create_order":
        return (
            f"订单已创建：订单号 {result.get('orderNo', '未知')}，"
            f"应付 {result.get('payableMinor', 0) / 100:.2f} 元，"
            f"状态 {result.get('status', '未知')}。"
        )
    if action == "cancel_order":
        return (
            f"订单 {result.get('orderNo', result.get('id', ''))} 已取消，"
            "库存和未使用优惠券将按后端事务规则释放。"
        )
    if action == "create_refund":
        return f"退款申请已创建，金额 {result.get('amountMinor', 0) / 100:.2f} 元；以退款回执为准。"
    return (
        f"支付单已创建：支付号 {result.get('paymentNo', '未知')}，"
        f"状态 {result.get('status', '未知')}。"
        "本操作仅发起支付，不会模拟支付成功。"
    )


def render_order_status_result(trace: ToolTrace) -> str:
    if not isinstance(trace.detail, dict):
        return "订单状态查询失败。"
    if not trace.ok:
        return str(trace.detail.get("message", "订单状态查询失败。"))
    order = trace.detail.get("order")
    if not isinstance(order, dict):
        return "交易后端未返回有效订单状态。"
    status = str(order.get("status", "UNKNOWN"))
    status_labels = {
        "PENDING_PAYMENT": "待支付",
        "PAID": "已支付",
        "COMPLETED": "已完成",
        "CANCELLED": "已取消",
        "EXPIRED": "已超时关闭",
        "REFUNDING": "退款中",
        "REFUNDED": "已退款",
    }
    label = status_labels.get(status, status)
    return (
        f"订单 {order.get('orderNo', order.get('id', '未知'))} 当前状态：{label}；"
        f"应付 {order.get('payableMinor', 0) / 100:.2f} 元。"
    )


__all__ = [
    "TransactionContext",
    "TRANSACTION_AUTH_PROVIDER_UNAVAILABLE",
    "ConfirmationStoreUnavailable",
    "TransactionOutcomeUnknown",
    "bind_transaction_context",
    "cancel_order_tool",
    "clear_transaction_confirmations",
    "create_order_tool",
    "create_payment_tool",
    "execute_confirmed_transaction",
    "extract_order_reference",
    "explicit_confirmation_action",
    "is_order_status_query",
    "preview_cancel_order_tool",
    "preview_order_tool",
    "preview_payment_tool",
    "query_order_status_tool",
    "render_order_status_result",
    "render_transaction_result",
    "_bind_authenticated_transaction_context",
]
