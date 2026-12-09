"""Read-only JD catalog adapter. Product IDs stay source-qualified in Agent state."""
from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

from .assets import REPO
from .budget import quoted_amounts
from .evidence import budget_match
from .telemetry import span, save_record
from .guide_mcp import dispatch

SOURCE = "jd_phone_dataset"
SOURCE_WORD = re.compile(r"京东|(?<![a-z0-9_])JD(?:\.com)?(?![a-z0-9_])", re.I)
HANDSET_CATEGORY = re.compile(r"手机(?:本体|整机|设备)?$|智能机$|功能机$|iPhone$", re.I)


def available_for_search(state, user):
    """The model may propose JD when the request or the active catalog supplies its source."""
    return state.get("catalog_source") == SOURCE or bool(SOURCE_WORD.search(user))


def catalog_query(action, fallback):
    # An explicitly empty title keyword requests a filter-only catalog lookup.
    if action.title_keyword is not None:
        return action.title_keyword.strip() or "手机"
    return action.search_query or fallback

def requested_limit(text):
    count = re.search(r"(?:找|选|挑|推荐|想看|想买|只要|给我|比较|对比)(?:出|上|到|其中的|其中)?\s*([一二两三四五六七八九十\d]+)\s*(?:款|部|台)", text)
    if count:
        values = quoted_amounts(count[1])
        if len(values) == 1:
            return min(50, max(1, values.pop() // 100))
    return None


def clear_candidates(state):
    state.update(shown=[], evidence={}, references=[])
    state.pop("_recall_pool", None)


def listing_summary(cards):
    prices = [p["price_cents"] for p in cards.values() if p.get("price_cents") is not None]
    text = f"本轮找到 {len(cards)} 款京东手机"
    if prices:
        bounds = [format(Decimal(n)/100,"f") for n in sorted({min(prices), max(prices)})]
        text += "，历史采集价为 " + " 至 ".join(bounds) + " 元"
    return text + "。"


def empty_summary(args):
    criteria = list(args.get("brands") or ([args["brand"]] if args.get("brand") else []))
    if args.get("query"):
        criteria.append(f'标题关键词“{args["query"]}”')
    if args.get("exclude_brands"):
        criteria.append("排除" + "、".join(args["exclude_brands"]))
    for key, label in (("min_cents", "采集价至少"), ("max_cents", "采集价不超过")):
        if key in args:
            criteria.append(f"{label} {Decimal(args[key]) / 100:f} 元")
    if args.get("condition"):
        criteria.append("全新" if args["condition"] == "new" else "二手")
    detail = "（" + "，".join(criteria) + "）" if criteria else ""
    return f"本次在京东手机历史库中没有找到符合条件的手机{detail}。"


@asynccontextmanager
async def session():
    from mcp import ClientSession, StdioServerParameters, stdio_client
    root = REPO / "jd-phone-backend"
    binary = Path(os.environ.get("JD_PHONE_MCP_BIN", root / "bin" / ("jd-phone-mcp.exe" if os.name == "nt" else "jd-phone-mcp")))
    db = Path(os.environ.get("JD_PHONE_MCP_DB", root / "jd-phones.db"))
    params = StdioServerParameters(command=str(binary), args=["serve", "-db", str(db)])
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        yield client


def search_args(query, constraints):
    brand = constraints.get("brand") or {}
    included = brand.get("include") or []
    excluded = brand.get("exclude") or []
    budget = constraints.get("budget") or {}
    category = constraints.get("category", "")
    if constraints.get("compatibility") or (category and not HANDSET_CATEGORY.search(category)):
        raise ValueError("京东手机库只收录手机本体，请确认是否改查本地商城")
    args = {key: budget[key] for key in ("min_cents", "max_cents", "target_cents") if budget.get(key) is not None}
    if len(included) == 1:
        args["brand"] = included[0]
    elif included:
        args["brands"] = included
    if excluded:
        args["exclude_brands"] = excluded
    if constraints.get("condition"):
        args["condition"] = constraints["condition"]
    keywords = SOURCE_WORD.sub(" ", query)
    for name in sorted(included + excluded, key=len, reverse=True):
        keywords = re.sub(r"(?:排除|不要|不含)?"+re.escape(name), " ", keywords, flags=re.I)
    keywords = re.sub(r"(?:智能)?手机(?:目录|数据集|库)?(?!壳|套|膜)", " ", keywords)
    keywords = re.sub(r"^(?:查找|查询|看看|查|在|上|的|或者|或|和|、|\s)+", "", keywords).strip()
    if keywords:
        args["query"] = keywords
    return args


def card(row, index, constraints):
    condition = constraints.get("condition")
    known = row.get("title_condition")
    status, reasons = "match", []
    if condition:
        if not known:
            status, reasons = "unknown", ["资料未注明成色"]
        elif known != condition:
            status, reasons = "conflict", ["标题标注的成色与要求不符"]
        else:
            reasons = ["成色来自标题标注"]
    if budget_match(row.get("sampled_price_cents"), constraints.get("budget")) == "outside_range":
        status = "conflict"
        reasons.append("采集价超出本轮预算范围")
    return dict(id="jd:"+row["id"], title=row["title"], brand=row["brand"], categories=["手机"],
                price_cents=row["sampled_price_cents"], price_source=SOURCE, display_index=index,
                match_status=status, match_reasons=reasons, specs=row.get("specs", {}), shop=row.get("shop", ""),
                url=row.get("url", ""))


async def execute(action, query, constraints, display_indices, directory, offset, on_dispatch, *, shown_only=False, limit=None):
    searching = action.tool == "jd.search_phones"
    name = "search_phones" if searching else "get_phone"
    calls = [search_args(query, constraints)] if searching else [
        {"id": pid.removeprefix("jd:")} for pid in action.product_ids]
    if searching and limit:
        calls[0]["limit"] = limit
    if searching and getattr(action, "load_skill", None) and "max_cents" in calls[0]:
        # Only change candidate ordering for guided comparisons, never the user's stored budget.
        calls[0].setdefault("target_cents", calls[0]["max_cents"])
    if searching and shown_only:
        if not display_indices:
            return []
        calls[0]["ids"] = [pid.removeprefix("jd:") for pid in display_indices]
    products = []
    with span(directory, "jd_"+name, query=query if searching else None, products=len(calls)):
        async with asyncio.timeout(12), session() as client:
            for index, args in enumerate(calls, offset+1):
                on_dispatch()
                data = await dispatch("jd", client, name, args)
                save_record(directory/f"jd-mcp-{index}.json", {"tool":name, "arguments":args, "result":data})
                if searching:
                    products = [card(row, i, constraints) for i, row in enumerate(data["phones"], 1)]
                else:
                    if data["id"] != args["id"]:
                        raise ValueError("京东详情返回的商品与所读 ID 不一致")
                    products.append(card(data, display_indices["jd:"+data["id"]], constraints))
    return products
