"""Translate validated shopping constraints into catalog-service predicates."""
from __future__ import annotations

import asyncio
from contextlib import closing
import re
import sys

from fastapi import HTTPException

from .assets import Catalog, SAVED
from .language import norm
from .latency import RECALL_TIMEOUT_SECONDS, run_with_timeout


def only_shown(text: str) -> bool:
    # A reference to earlier requirements alone does not restrict the product set.
    scope = r"(?:刚才|刚刚|上轮|上一轮|之前|上面|刚推荐的?|已展示的?|这|那)(?:推荐的?|展示的?|看到的?|的)?[这些那几\d一二三四五六七八九十]*[款件个](?:商品|手机|产品)?(?:当中|里面|之中|里|中)"
    match = re.search(scope, text)
    return bool(match and not re.search(r"(?:别|不要|不用|不必|不限于|不限|不局限于|不局限)[只仅限于在]*$", text[:match.start()]))


def has_catalog_scope(constraints: dict) -> bool:
    budget = constraints.get("budget") or {}
    brand = constraints.get("brand") or {}
    return bool(constraints.get("category") or brand.get("include") or brand.get("exclude")
                or any(budget.get(key) is not None for key in ("min_cents", "max_cents")))


def predicates(catalog: Catalog, query: str, constraints: dict) -> dict | None:
    resolved = catalog.resolve(constraints)
    params = {}
    terms = []
    def names(kind, ids):
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return [row[0] for row in catalog.db.execute(
            f"SELECT DISTINCT name FROM aliases WHERE kind=? AND id IN ({marks}) ORDER BY name", [kind, *ids])]
    for mode, key in (("include", "brands"), ("exclude", "excludedBrands")):
        requested = (constraints.get("brand") or {}).get(mode, [])
        if not requested:
            continue
        mapping = resolved["brand"][mode]
        if not mapping["ids"] or mode == "exclude" and mapping["unresolved"]:
            return None
        aliases = names("brand", mapping["ids"])
        params[key] = list(dict.fromkeys([*aliases, *requested]))
        terms.extend(aliases)
    category = constraints.get("category")
    if category:
        if not resolved["category"]:
            return None
        terms.append(category)
        for level in (1, 2, 3):
            ids = [cid for cid in resolved["category"] if cid.startswith(f"{level}:")]
            if ids:
                params[f"level{level}"] = names("category", ids)
    for source, key in (("min_cents", "minPrice"), ("max_cents", "maxPrice")):
        value = (constraints.get("budget") or {}).get(source)
        if value is not None:
            params[key] = value
    residual = norm(query)
    for term in sorted(set(terms), key=len, reverse=True):
        residual = residual.replace(norm(term), "")
    if residual:
        params["titleTerm"] = residual[:160]
    return params


def posting_page(term: str, after: int):
    # Read matching rows in index order. No top-K cut occurs before the price/identity join.
    from .ann import Lexical
    lex = Lexical()
    with closing(lex.db), closing(lex.mapping):
        root = str(SAVED.parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from build_baseline_f71 import terms
        tokens = dict.fromkeys(terms(term).split())
        expression = " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)
        if not expression:
            return [], after
        rows = [row[0] for row in lex.db.execute(
            "SELECT rowid FROM words WHERE words MATCH ? AND rowid > ? ORDER BY rowid LIMIT 256",
            (expression, after))]
        return lex.docids([row - 1 for row in rows]), rows[-1] if rows else after


async def collect_ids(fields, ids):
    from ..api.browser_identity import _java
    from .guide_mcp import dispatch, java_tools
    client = java_tools()
    params = dict(fields)
    term = params.pop("titleTerm", "")
    async def select(page=None):
        args = dict(params)
        if client is not None:
            if page is not None:
                args["documentIds"] = [int(pid) for pid in page]
            return await dispatch("java", client, "filter_products", {"filters": args})
        if page is not None:
            args["documentIds"] = ",".join(page)
        return await _java("GET", "/api/products/guide-candidates", params=args)
    if term:
        after = 0
        while len(ids) < 160:
            page, after = await asyncio.to_thread(posting_page, term, after)
            if not page:
                break
            accepted = set(await select(page))
            ids.extend(pid for pid in page if pid in accepted)
            if len(page) < 256:
                break
    if len(ids) < 160 and (not term or any(key in params for key in ("brands", "level1", "level2", "level3"))):
        ids.extend(await select())


async def catalog_candidates(query, constraints):
    catalog = Catalog()
    try:
        params = predicates(catalog, query, constraints)
    finally:
        catalog.close()
    if params is None:
        return [], {}, False
    ids = []
    partial = False
    try:
        await run_with_timeout(lambda: collect_ids(params, ids), RECALL_TIMEOUT_SECONDS)
    except TimeoutError:
        if not ids:
            raise
        partial = True
    except HTTPException as exc:
        if exc.status_code < 500:
            raise
        raise CatalogUnavailable() from exc
    return list(dict.fromkeys(ids))[:160], params, partial


class CatalogUnavailable(RuntimeError):
    pass
