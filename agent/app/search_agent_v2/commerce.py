"""Read-only source verification and current local-commerce offers for v2.

The verified KuaiSearch item ID is the catalog primary key. This module never creates orders, credentials or scopes.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from fastapi import HTTPException

from .item_ids import item_id
from .assets import ITEMS_SHA, REPO
from ..catalog_data import EvidenceStore, decode_record
from ..settings import settings

_sources = ThreadPoolExecutor(max_workers=1, thread_name_prefix="v2-source-evidence")
_store = None
_resolve_slots = asyncio.Semaphore(4)


class BoundEvidenceStore(EvidenceStore):
    """Read the registered immutable version without rehashing its 1GB sidecar.

    record() still checks EACH selected source record's original bytes. The
    tiny version manifest remains pinned; online work never scans all products.
    """
    def __init__(self, directory, *, expected_manifest_sha256):
        from ..catalog_data import digest
        self.root = Path(directory).resolve()
        manifest = self.root/"MANIFEST.json"
        if digest(manifest) != expected_manifest_sha256: raise ValueError("metadata version binding mismatch")
        self.manifest = json.loads(manifest.read_text(encoding="utf-8"))
        if self.manifest.get("status") != "COMPLETE" or self.manifest.get("version") != "catalog-data-repair-v1":
            raise ValueError("metadata incomplete or unsupported")
        sidecar = self.root/"metadata.sqlite"
        if sidecar.stat().st_size != self.manifest["artifacts"]["metadata.sqlite"]["bytes"]:
            raise ValueError("metadata sidecar size differs from registered version")
        self.db = sqlite3.connect(sidecar.as_uri()+"?mode=ro",uri=True)
        self.db.execute("PRAGMA query_only=ON")
        self.db.execute("PRAGMA mmap_size=268435456")
        self.manifest_sha256 = expected_manifest_sha256
        self.source = None

    def close(self):
        if self.source is not None:
            self.source.close()
        super().close()

    def search_records(self, ids):
        # This connection and source handle are confined to the evidence thread.
        if not ids:
            return {}
        if self.source is None:
            self.source = Path(self.manifest["sources"]["kuaisearch"]["path"]).open("rb", buffering=0)
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.execute(
            "SELECT docid,byte_offset,byte_length,record_sha256 FROM records "
            f"WHERE source='kuaisearch' AND docid IN ({placeholders}) ORDER BY byte_offset", ids)
        records = {}
        for docid, offset, length, expected in rows:
            self.source.seek(offset)
            data = self.source.read(length)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("source record bytes changed")
            record = decode_record("kuaisearch", data)
            if record["docid"] != docid:
                raise ValueError("source record identity mismatch")
            records[docid] = record["raw"], expected
        if len(records) != len(set(ids)):
            raise ValueError("document not in bound metadata store")
        return records


def enabled():
    return (settings.commerce_workspace_local_offers_enabled
            and settings.commerce_workspace_external_catalog_enabled)


def _identities(products):
    # EvidenceStore's SQLite connection is created and used on this one thread.
    # The registered manifest is checked once; source bytes on EVERY read.
    global _store
    if _store is None:
        registry = json.loads((REPO / "datasets/registry.json").read_text(encoding="utf-8"))
        _store = BoundEvidenceStore(settings.catalog_workspace_metadata_path,
            expected_manifest_sha256=registry["externalSearchCorpora"]["metadataManifestSha256"])
        if _store.manifest["sources"]["kuaisearch"]["sha256"] != ITEMS_SHA:
            _store.close()
            _store = None
            raise ValueError("v2 source and commerce evidence are not bound to the same corpus")
    ids = ["kuaisearch:" + item_id(product["id"]) for product in products]
    records = _store.search_records(ids)
    result = []
    for product in products:
        docid = item_id(product["id"])
        raw, record_sha = records["kuaisearch:" + docid]
        if (raw["item_title"] != product["title"]
                or str(raw.get("brand_id", "")) != product["brand_id"]
                or [str(raw.get(f"category_level{i}_id") or "0") for i in (1, 2, 3)]
                   != [c.split(":", 1)[1] for c in product["category_ids"]]):
            raise ValueError("v2 catalog payload differs from verified source record")
        result.append(dict(source="kuaisearch", sourceItemId=docid,
                           rawSha256=record_sha))
    return result


def unavailable(product, reason):
    # Never fall back to SIMULATED_DEMO_V1 when trading mode is enabled.
    return {**product, "price_cents": None, "price_source": "commerce_unavailable",
            "commerce": {"product_id": None, "purchasable": False, "reason": reason}}


def publishable_offer(product: dict) -> bool:
    return (product.get("match_status") == "match"
            and verified_offer(product))


def verified_offer(product: dict) -> bool:
    offer = product.get("commerce") or {}
    price = product.get("price_cents")
    available = offer.get("available")
    return (type(price) is int and price >= 0
            and bool(offer.get("product_id")) and offer.get("currency") == "CNY"
            and offer.get("purchasable") is True and type(available) is int and available > 0)


async def enrich(products: list[dict]) -> list[dict]:
    if not products or not enabled():
        return products
    from ..api import commerce_workspace as ws
    from .quote_trace import mark, current_batch
    from .guide_mcp import dispatch, java_tools
    client = java_tools()
    mark("source_verification")
    identities = await asyncio.get_running_loop().run_in_executor(_sources, _identities, products)
    mark("source_verified")
    mapped = {}
    try:
        batches=[identities[start:start+20] for start in range(0,len(identities),20)]
        async def resolve(batch):
            body = {"identities":batch,"includeOffers":True,"displayOnly":True,"nativeKeys":True}
            for attempt in range(2):
                try:
                    async with _resolve_slots:
                        if client is not None:
                            trace = current_batch.get()
                            if trace:
                                trace.dispatch()
                            rows = await dispatch("java", client, "get_offers", {"identities": batch})
                            if trace:
                                trace.mark("http_returned", status=200, transport="mcp")
                            return rows
                        return await ws.auth._java("POST", "/api/products/resolve-sources", body=body)
                except HTTPException as exc:
                    if attempt or exc.status_code != 503:
                        raise
                    # The catalog can finish filling Redis after its first wait expires.
                    await asyncio.sleep(.15)
        results=await asyncio.gather(*(resolve(batch) for batch in batches),return_exceptions=True)
        for batch,rows in zip(batches,results):
            if isinstance(rows,BaseException):raise rows
            expected = {(i["source"], i["sourceItemId"]): i["rawSha256"] for i in batch}
            if not isinstance(rows, list):
                raise ValueError("commerce resolver returned invalid contract")
            for row in rows:
                identity = (row["source"], row["sourceItemId"])
                docid = row["sourceItemId"]
                pid = row["productId"]
                if (identity not in expected or expected[identity] != row["rawSha256"] or docid in mapped
                        or pid != docid):
                    raise ValueError("commerce resolver identity/provenance mismatch")
                mapped[docid] = row
    except HTTPException as exc:
        if exc.status_code not in {429, 502, 503, 504}:
            raise
        return [unavailable(p, "交易报价服务暂不可用") for p in products]

    def offer(product, identity):
        row = mapped.get(item_id(product["id"]))
        if row is None:
            return unavailable(product, "暂未取得该来源商品的展示报价")
        quote = row.get("offer")
        if not isinstance(quote, dict):
            return unavailable(product, "展示报价缓存暂无记录")
        card = {"priceMinor":quote.get("priceMinor"), "currency":quote.get("currency"),
                "priceKind":quote.get("kind"), "available":quote.get("available"),
                "purchasable":quote.get("canPurchase") is True,
                "catalogEligible":quote.get("externalCatalogEligible") is True}
        price = card["priceMinor"]
        if card["currency"] != "CNY" or type(price) is not int or price < 0:
            return unavailable(product, "缺少可用的人民币报价")
        return {**product, "price_cents": price, "price_source": card["priceKind"],
                "commerce": {"product_id": str(row["productId"]),
                    "raw_sha256": identity["rawSha256"], "currency": card["currency"],
                    "available": card["available"], "purchasable": card["purchasable"],
                    "catalog_eligible": card["catalogEligible"], "quoted_at": (row["quotedAtMs"]/1000 if type(row.get("quotedAtMs")) is int else time.time()),
                    "reason": "" if card["purchasable"] else "当前无可用库存或购买权限"}}

    return [offer(p, i) for p, i in zip(products, identities)]


async def selected_product(docid):
    from .assets import Catalog
    catalog = Catalog()
    try:
        products = catalog.get([docid])
    finally:
        catalog.close()
    if len(products) != 1:
        raise HTTPException(409, "来源商品已不可读取，请重新搜索")
    return (await enrich(products))[0]
