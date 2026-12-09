"""Local asset paths and immutable-source catalog preparation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from contextlib import contextmanager

from .item_ids import item_id as native_id
from .core import CATALOG_TYPES, norm, simulated_price

REPO = Path(__file__).resolve().parents[3]
DATA = Path(os.environ.get("SEARCH_AGENT_V2_DATA", "D:/agent-datasets/search-agent-v2-20261107"))
REPLICA = Path("D:/agent-datasets/kuaisearch-full-replica-20260927")
SAVED = REPLICA / "artifacts/f71-final"
ITEMS = Path("D:/agent-datasets/kuaisearch-lite-09807c773ce67360ed8df30842e372182fcf7ad9/items_lite.train.jsonl")
QWEN = Path(os.environ.get("SEARCH_AGENT_V2_QWEN", "D:/agent-models/Qwen3-4B-Instruct-2507/model"))
CE = Path("D:/agent-datasets/search-closure-v1/training-preparation/runs/pairwise-lora-v1/checkpoints/epoch-2")
COLBERT = REPO / ".runtime/bge-m3-colbert-v1/model"
SITE = REPO / ".runtime/search-agent-v2-20261107/site"
DB = DATA / "catalog-v1.sqlite"
ITEMS_SHA = "5c04e031324a37636afb2f822a4d862378d7f54eada93875d686fa8f31bd2621"
UNKNOWN_NAMES = {"", "无品牌", "其他", "其它", "other", "unknown", "none", "null", "无"}


@contextmanager
def device_lease():
    """Serialize new-model phases across BFF/CLI processes on this Windows host."""
    import msvcrt
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA/"device.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0"); lock.flush()
        deadline = time.monotonic()+1800
        while True:
            try:
                lock.seek(0); msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Local model device queue timed out")
                time.sleep(.25)
        try:
            yield
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)


def dump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".partial")
    partial.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(partial, path)


def build_catalog():
    DATA.mkdir(parents=True, exist_ok=True)
    receipt = DATA / "catalog-v1.json"
    if receipt.exists() and DB.exists():
        obj = json.loads(receipt.read_text(encoding="utf-8"))
        if obj.get("source_sha256") == ITEMS_SHA and obj.get("rows") == 6634118:
            print(json.dumps({"status": "already_built", **obj}), flush=True)
            return
        raise ValueError("Existing catalog receipt differs")
    partial = DB.with_suffix(".partial.sqlite")
    if partial.exists():
        raise RuntimeError(f"Unfinished build retained; inspect before replacing: {partial}")
    db = sqlite3.connect(partial)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
    db.execute("CREATE TABLE aliases (kind TEXT, name TEXT, id TEXT, PRIMARY KEY(kind,name,id)) WITHOUT ROWID")
    digest, started, rows = hashlib.sha256(), time.monotonic(), 0
    batch, aliases = [], set()
    with ITEMS.open("rb") as stream:
        for raw in stream:
            digest.update(raw)
            obj = json.loads(raw)
            iid, bid = str(obj["item_id"]), str(obj.get("brand_id", ""))
            brand = str(obj.get("brand_name") or "")
            names = [str(obj.get(f"category_level{i}_name") or "") for i in (1, 2, 3)]
            ids = [str(obj.get(f"category_level{i}_id") or "0") for i in (1, 2, 3)]
            known = norm(brand) not in UNKNOWN_NAMES and bid not in ("", "0", "2")
            item = {"id": iid, "title": obj["item_title"], "brand_id": bid,
                    "brand": brand, "brand_known": known, "categories": names,
                    "category_ids": [f"{level}:{v}" for level, v in enumerate(ids, 1)],
                    "raw_category_ids": list(map(int, ids)),
                    "price_cents": simulated_price(iid, obj["item_title"], names),
                    "price_source": "SIMULATED_DEMO_V1", "source": "KuaiSearch items_lite"}
            batch.append((int(iid), json.dumps(item, ensure_ascii=False, separators=(",", ":"))))
            if known:
                # Same spelling with multiple source IDs stays ambiguous.
                for name in [brand, *re.split(r"[/／]", brand)]:
                    if norm(name) not in UNKNOWN_NAMES:
                        aliases.add(("brand", norm(name), bid))
            for level, (name, cid) in enumerate(zip(names, ids), 1):
                if cid != "0" and name:
                    aliases.add(("category", norm(name), f"{level}:{cid}"))
            rows += 1
            if len(batch) >= 20000:
                db.executemany("INSERT INTO items VALUES (?,?)", batch)
                db.executemany("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", aliases)
                db.commit()
                batch.clear(); aliases.clear()
                if rows % 200000 == 0:
                    print(json.dumps({"rows": rows, "seconds": round(time.monotonic()-started, 1)}), flush=True)
    db.executemany("INSERT INTO items VALUES (?,?)", batch)
    db.executemany("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", aliases)
    db.commit()
    if rows != 6634118 or digest.hexdigest() != ITEMS_SHA:
        db.close()
        raise ValueError("Source row count/hash changed; incomplete derived catalog retained")
    alias_count = db.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
    db.close()
    os.replace(partial, DB)
    obj = {"rows": rows, "aliases": alias_count, "source": str(ITEMS), "source_sha256": digest.hexdigest(),
           "price_source": "SIMULATED_DEMO_V1", "seconds": round(time.monotonic()-started, 1), "db_bytes": DB.stat().st_size}
    dump(receipt, obj)
    print(json.dumps(obj), flush=True)


class Catalog:
    def __init__(self):
        if not (DATA / "catalog-v1.json").exists():
            raise RuntimeError("Derived catalog not prepared")
        self.db = sqlite3.connect(DB.as_uri()+"?mode=ro", uri=True)
        pending = Path("D:/agent-datasets/kuaisearch-cleaning-learning-20261107/brand-clean-v1/pending_review.json")
        self.pending_brands = set(json.loads(pending.read_text(encoding="utf-8")).get("same_id_unresolved_names",{})) if pending.exists() else set()

    def get(self, ids: list[str]) -> list[dict]:
        item_ids = list(dict.fromkeys(int(native_id(did)) for did in ids))
        rows = {}
        for start in range(0, len(item_ids), 500):
            batch = item_ids[start:start+500]
            placeholders = ",".join("?" for _ in batch)
            rows.update(self.db.execute(f"SELECT id,payload FROM items WHERE id IN ({placeholders})", batch))
        result = []
        for item_id in item_ids:
            if item_id in rows:
                product = json.loads(rows[item_id])
                product["id"] = str(item_id)
                if product["brand_id"] in self.pending_brands:
                    product.update(brand_known=False,brand_review="unresolved_source_identity")
                result.append(product)
        return result

    def resolve(self, constraints: dict) -> dict:
        output = {"brand": {}, "category": []}
        for mode in ("include", "exclude"):
            ids, unresolved = set(), []
            for name in (constraints.get("brand") or {}).get(mode, []):
                found = [r[0] for r in self.db.execute("SELECT id FROM aliases WHERE kind='brand' AND name=?", (norm(name),))]
                if len(found) == 1 and found[0] not in self.pending_brands:
                    ids.update(found)
                elif (norm(name) in {"苹果", "apple", "苹果/apple"} and "132" in found and "132" not in self.pending_brands
                      and constraints.get("category") in {"手机", "智能手机", "手机设备", "二手手机"}):
                    # Catalog 132 is the Apple mobile identity verified in actual phone candidates.
                    # The other source IDs remain unmerged and are not included by this alias.
                    ids.update(found if mode == "exclude" else ["132"])
                else:
                    unresolved.append(name)
            output["brand"][mode] = {"ids": sorted(ids), "unresolved": unresolved}
        category = constraints.get("category")
        # Small, explicit product-type vocabulary; never fuzzy-guess an ID.
        phones = ["手机", "手机设备", "二手手机"]
        umbrellas = ["雨伞及防雨用品", "儿童雨伞/防晒伞"]
        equivalents = {"手机": phones, "智能手机": phones,
                       "滑板": ["滑板运动器材"], "伞": umbrellas, "雨伞": umbrellas,
                       "手机壳": ["手机壳配件", "手机壳/保护套定制"],
                       "空调": ["空调设备"],
                       **{kind: leaves for kind, (leaves, _) in CATALOG_TYPES.items()}}
        if category:
            names = equivalents.get(category, [category])
            for name in names:
                output["category"].extend(r[0] for r in self.db.execute("SELECT id FROM aliases WHERE kind='category' AND name=?", (norm(name),)))
        return output

    def close(self):
        self.db.close()


if __name__ == "__main__":
    build_catalog()
