"""Read a paid order from the logged-in owner's ledger, then resolve its exact product."""
import asyncio
import copy
from datetime import datetime, timezone
import re

from fastapi import HTTPException

from ..api.browser_identity import _java
from .contracts import Decision
from .language import norm
from .presentation import finish_turn
from .telemetry import span
from .guide_mcp import dispatch, java_tools

_QUESTION = re.compile(
    r"(?:请问|帮我(?:查一下|看看)|查一下)?(?:我)?(?:上次|上回|最近一次|最后一次)"
    r"(?:买|购买)(?:过)?的(?:那[个件款台只])?(.+?)(?:是什么(?:型号)?|是哪(?:一)?[个件款台种只]|叫什么(?:名字)?)"
)
_PAID = {"PAID", "COMPLETED", "REFUNDING", "REFUNDED"}


def purchase_subject(message):
    match = _QUESTION.fullmatch(message.strip().strip("。？?！! ").strip())
    return match[1].strip() if match and match[1].strip() else None


async def latest_purchase(subject, token):
    client = java_tools()
    params = {"size": "100"}
    best_key, best = None, None
    cursors = set()
    while True:
        if client is None:
            page = await _java("GET", "/api/orders/page", access_token=token, params=params)
        else:
            page = await dispatch("java", client, "list_my_orders", {"cursor": params.get("cursor")}, token=token)
        for order in page["orders"]:
            if order["status"] not in _PAID or not order.get("paidAt"):
                continue
            key = (datetime.fromisoformat(order["paidAt"]), order["id"])
            if best_key is not None and key <= best_key:
                continue
            lines = [line for line in order["items"] if line["itemType"] == "PRODUCT"
                     and norm(subject) in norm(line["titleSnapshot"])]
            if lines:
                best_key = key
                best = {k: order[k] for k in ("orderNo", "paidAt", "payableMinor", "status", "currency")}
                best["items"] = [{"itemId": str(line["itemId"]), "title": line["titleSnapshot"],
                                  "quantity": line["quantity"]} for line in lines]
        if not page["hasMore"]:
            return best
        cursor = page["nextCursor"]
        if not cursor or cursor in cursors:
            raise HTTPException(502, "订单分页读取不完整")
        cursors.add(cursor)
        params = {**params, "cursor": cursor}


async def current_card(line):
    pid = line["itemId"]
    card = {"itemId": pid, "title": line["title"], "status": "unverified"}
    try:
        client = java_tools()
        if client is None:
            view = await _java("GET", f"/api/products/{int(pid)}/purchase-view")
        else:
            view = await dispatch("java", client, "get_purchase_view", {"product_id": int(pid)})
    except HTTPException as error:
        if error.status_code == 404:
            card["status"] = "delisted"
        return card
    product, offer = view["product"], view["offer"]
    if str(product["id"]) != pid:
        return card
    if offer.get("lifecycleStatus") != "ACTIVE":
        if offer.get("lifecycleStatus"):
            card["status"] = "delisted"
        return card
    return {**card, "title": product["title"], "status": "active",
            "priceMinor": offer.get("priceMinor"), "available": offer.get("available"),
            "currency": offer.get("currency")}


async def purchase_turn(state, message, subject, token, directory, started):
    purchase = None
    tool_count = 0
    if not token:
        reply = "请先登录，再查询你上次购买的商品。"
    else:
        try:
            with span(directory, "purchase_history", query=subject):
                tool_count += 1
                async with asyncio.timeout(20):
                    purchase = await latest_purchase(subject, token)
        except (HTTPException, TimeoutError) as exc:
            reply = ("登录已失效，请重新登录后再查。" if getattr(exc, "status_code", None) == 401
                     else "这次未能读完订单记录，请稍后再查。")
        else:
            if purchase:
                with span(directory, "purchase_product", products=len(purchase["items"])):
                    tool_count += 1
                    purchase["cards"] = [await current_card(line) for line in purchase["items"]]
                purchase["checkedAt"] = datetime.now(timezone.utc).isoformat()
                titles = "、".join(dict.fromkeys(line["title"] for line in purchase["items"]))
                reply = f"你上次购买的{subject}是「{titles}」。"
            else:
                reply = f"没有查到买过的{subject}。"
    state = copy.deepcopy(state)
    state.update(shown=[], references=[], evidence={})
    return finish_turn(state, message, directory, Decision(action="answer", text=reply), {}, started,
                       merged=False, answer_mode="purchase_history", tool_count=tool_count, purchase=purchase)
