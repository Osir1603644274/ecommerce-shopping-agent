"""Read-only phone reference MCP. A JD binding identifies a title, not a physical device."""
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from mcp import Client
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

ROOT = Path(__file__).resolve().parents[3]
DIRECTORY = ROOT / "datasets/knowledge/jd-phone-guide"
NAMES = {"get_phone_knowledge", "search_phone_knowledge"}


@lru_cache(maxsize=1)
def _index():
    result = json.loads((DIRECTORY/"index.json").read_text(encoding="utf8"))
    result["by_key"] = {m["model_key"]:m for m in result["models"]}
    return result


def _normalize(text):
    return re.sub(r"[\s_-]+", "", text.casefold())


def _jd(item):
    return item if item.startswith("jd:") else "jd:"+item if item.isascii() and item.isdecimal() else item


def _verified(ids):
    path = Path(os.environ.get("JD_PHONE_MCP_DB", ROOT/"jd-phone-backend/jd-phones.db"))
    if not ids or not path.is_file():
        return set()
    hashes = _index()["title_sha256"]
    metadata = _index()["identity_sha256"]
    db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)
    try:
        if not {"id","title","brand","specs"} <= {c[1] for c in db.execute("pragma table_info(phones)")}:
            return set()
        q = "select id,title,brand,specs from phones where id in ("+",".join("?" for _ in ids)+")"
        verified = set()
        for i, title, brand, raw in db.execute(q, [j[3:] for j in ids]):
            key = "jd:"+i
            try:
                spec = json.loads(raw)
            except (ValueError,TypeError):
                continue
            if not isinstance(spec,dict) or not isinstance(title,str):
                continue
            payload = [brand,spec.get("商品名称"),spec.get("CPU型号")]
            if (hashlib.sha256(title.encode()).hexdigest()==hashes.get(key) and
                    hashlib.sha256(json.dumps(payload).encode()).hexdigest()==metadata.get(key)):
                verified.add(key)
        return verified
    finally:
        db.close()


def get_phone_knowledge(model_keys: list[str] | None = None, item_ids: list[str] | None = None) -> dict:
    """按标准机型或京东商品 ID 批量读取资料。两种条件同时给出时只返回交集。"""
    if not model_keys and not item_ids:
        raise ValueError("至少提供一个型号或京东商品 ID")
    if len(model_keys or []) > 50 or len(item_ids or []) > 50:
        raise ValueError("每批最多 50 个编号")
    index = _index()
    by_key = index["by_key"]
    ids = list(dict.fromkeys(_jd(i) for i in item_ids or []))
    available = _verified([i for i in ids if i in index["bindings"]])
    found = {}
    unknown = []
    for item in ids:
        key = index["bindings"].get(item)
        if item not in available or (model_keys is not None and key not in model_keys):
            unknown.append(item)
        else:
            found.setdefault(key, []).append(item)
    if item_ids is None:
        for key in model_keys or []:
            if key in by_key:
                found[key] = []
    models = [dict(deepcopy(by_key[key]),item_ids=bound) for key,bound in found.items()]
    return {"models": models, "unresolved_ids": unknown,
            "unresolved_keys": [k for k in model_keys or [] if k not in by_key],
            "updated": index["date"], "thermal_ranking_supported": False,
            "price_basis": "京东商品服务仅提供历史采集价，当前售价未知。"}


def search_phone_knowledge(query: str, item_ids: list[str] | None = None, limit: int = 10) -> dict:
    """按型号别名或游戏、散热、续航查询证据。只在给定的京东候选范围内检索。"""
    if not 1 <= limit <= 50 or not query.strip() or len(query) > 200:
        raise ValueError("请输入 1～200 字的查询和 1～50 的返回条数")
    ix = _index()
    pool = get_phone_knowledge(model_keys=list(ix["by_key"]),item_ids=item_ids)
    term = _normalize(query)
    fields = set()
    for pattern, field in [(r"帧率|游戏|电竞|王者|原神|吃鸡|和平精英","gaming_fps"),
                           (r"温度|发热|散热","surface_temperature"),(r"续航|耗电","battery_test"),
                           (r"刷新率|高刷","refresh_rate"),(r"电池","battery"),(r"芯片|处理器","chip")]:
        if re.search(pattern,term):
            fields.add(field)
    scores = []
    for row in pool["models"]:
        names = {_normalize(n) for n in [row["name"],row["model_key"],*row["aliases"]]}
        exact = term in names
        matches = (any(term in n for n in names) if not fields else False)
        if not exact and not matches and not fields:
            continue
        if fields and not exact:
            residue = re.sub("散热|温度|发热|性能|游戏|打|电竞|适合|手机|推荐|高刷|刷新率|帧率|续航|耗电|电池|芯片|处理器|王者荣耀|原神|和平精英|王者|吃鸡|的|哪款|怎么样|如何|最好|[，？?]", "", term)
            if residue and not any(residue in n for n in names):
                continue
            if residue in names:
                exact = True
        score = sum(1 for f in row["facts"] if f["field"] in fields)
        if fields and not score and not exact:
            continue
        game = next((n for n in ("原神","王者","和平精英") if n in term),None)
        if game and not any(game in f["conditions"] and f["authority"]=="independent_test" for f in row["facts"]):
            continue
        scores.append((exact,score,row))
    exact_only = any(x[0] for x in scores)
    scores.sort(key=lambda x: x[1],reverse=True)
    pool["models"] = [row for exact,_,row in scores if exact or not exact_only][:limit]
    return pool


def build_server():
    server = MCPServer("jd-phone-wiki", version=_index()["date"])
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    server.tool(annotations=read)(search_phone_knowledge)
    server.tool(annotations=read)(get_phone_knowledge)
    return server


async def call_phone_tool(name: str, arguments: dict) -> dict:
    """Call the same two SDK tools locally, with no socket or model-visible file paths."""
    if name not in NAMES:
        raise ValueError("未知手机知识工具")
    async with Client(build_server(), read_timeout_seconds=5) as client:
        result = await client.call_tool(name, arguments)
        if result.is_error:
            raise ValueError("手机知识查询失败")
        payload = result.structured_content
        if payload is None:
            payload = json.loads(result.content[0].text)
        if not isinstance(payload,dict) or not isinstance(payload.get("models"),list):
            raise ValueError("手机知识结果格式错误")
        return payload


if __name__ == "__main__":
    build_server().run(transport="stdio")
