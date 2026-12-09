import asyncio
from collections import Counter
import hashlib
import json
import sqlite3

import pytest
from mcp import Client

from agent.app.search_agent_v2 import phone_wiki as wiki
from scripts import build_jd_phone_wiki as source


def test_cards_match_sources_and_are_disjoint():
    index = json.loads((wiki.DIRECTORY / "index.json").read_text(encoding="utf8"))
    assert len(index["models"]) == 20
    assert index["models"] == [source.make_model(r) for r in source.CATALOG]
    for model in index["models"]:
        assert (wiki.DIRECTORY / model["document"]).read_text(encoding="utf8") == source.markdown(model)
        assert all(index["bindings"][i] == model["model_key"] for i in model["item_ids"])
        for fact in model["facts"]:
            assert fact["source_url"].startswith("https://") and fact["checked_on"] and fact["conditions"]
            if fact["field"] in ("gaming_fps","surface_temperature","battery_test"):
                assert fact["authority"] == "independent_test"
    assert len(index["bindings"]) == 48
    assert set(index["bindings"]).isdisjoint(index["pending"])
    assert set(index["bindings"]) | set(index["pending"]) == set(index["title_sha256"])
    assert set(index["bindings"]) == set(index["identity_sha256"])


def test_reviewed_games_match_original_protocols_and_sources():
    reviewed = {
        "iqoo-7": ("529/485", "2021-01-11", "59.7", "Monster"),
        "iqoo-neo5-lite": ("553/639", "2021-05-26", "52.8", "25 ℃"),
        "iqoo-neo5s": ("593/628", "2021-12-20", "43.81", "测试固件"),
        "iqoo-z5": ("577/050", "2021-09-23", "39.58", "清籁岛"),
        "oppo-k9-pro": ("577/690", "2021-09-26", "46.78", "关闭动态模糊"),
        "realme-gt-neo2": ("576/981", "2021-09-23", "49.06", "15 分钟"),
        "redmi-k40-gaming": ("548/813", "2021-04-28", "46.4", "疑似 50 帧限制"),
    }
    seen = Counter()
    for model in wiki._index()["models"]:
        for f in model["facts"]:
            assert "price" not in f["field"]
            if f["authority"] not in {"independent_test","manufacturer_claim"}:
                continue
            slug, date, avg, condition = reviewed[model["model_key"]]
            assert f["source_url"] == f"https://www.ithome.com/0/{slug}.htm"
            assert f["published_on"] == date and date in f["conditions"]
            if f["field"]=="gaming_fps" and avg in f["value"]:
                assert condition in f["conditions"]
                seen[model["model_key"]] += 1
            if f["field"]=="surface_temperature":
                assert any(x in f["value"] for x in ("正面","背面","后盖"))
                assert "室温" in f["conditions"] and "分钟" in f["conditions"]
            if "100 分钟" in f["value"]:
                assert f["authority"]=="manufacturer_claim"
            if "43.81" in f["value"]:
                assert "不含插帧" in f["value"]
    assert seen == Counter(reviewed.keys())


def test_variant_specific_and_need_queries():
    def names(query):
        return [m["model_key"] for m in wiki.search_phone_knowledge(query)["models"]]
    assert names("红米 K40") == ["redmi-k40"]
    assert names("Redmi K40 游戏增强版") == ["redmi-k40-gaming"]
    assert names("iQOO Neo5") == ["iqoo-neo5"]
    assert names("iQOO Neo5S") == ["iqoo-neo5s"]
    assert names("iQOO Neo5 活力版") == ["iqoo-neo5-lite"]
    assert names("华为 nova 8 SE 5G") == []
    assert names("nova 8 SE 4G") == ["huawei-nova8-se-4g"]
    assert names("iQOO Z5 散热") == ["iqoo-z5"]
    assert "redmi-k40-gaming" in names("打游戏")
    assert names("iPhone 13 Pro Max") == []
    assert not wiki.search_phone_knowledge("散热")["thermal_ranking_supported"]
    assert wiki.get_phone_knowledge(["not-a-model"])["unresolved_keys"] == ["not-a-model"]
    assert wiki.get_phone_knowledge(["iqoo-7"])["models"][0]["item_ids"] == []
    with pytest.raises(ValueError):
        wiki.get_phone_knowledge(item_ids=["1"] * 51)
    with pytest.raises(ValueError):
        wiki.search_phone_knowledge("   ")


def test_stale_titles_unknown_ids_and_model_intersection(tmp_path, monkeypatch):
    db = tmp_path/"catalog.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE phones(id TEXT PRIMARY KEY, title TEXT)")
        conn.execute("INSERT INTO phones VALUES(?,?)", ("100021211862","Redmi K40 Pro+"))
    monkeypatch.setenv("JD_PHONE_MCP_DB", str(db))
    ids = ["jd:100021211862","jd:100021205488","local:100021211862","jd:unknown"]
    row = wiki.get_phone_knowledge(item_ids=ids)
    assert row["unresolved_ids"]==ids and not row["models"]
    assert not wiki.get_phone_knowledge(model_keys=["redmi-k40"], item_ids=[])["models"]


def test_mcp_schema_and_boundaries():
    async def run():
        async with Client(wiki.build_server()) as client:
            tools = (await client.list_tools()).tools
            assert {t.name for t in tools} == wiki.NAMES
            assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)
        rows = await wiki.call_phone_tool("search_phone_knowledge",{"query":"适合打游戏的手机"})
        assert len(rows["models"]) == 7
        with pytest.raises(ValueError):
            await wiki.call_phone_tool("buy",{})
    asyncio.run(run())


def test_public_catalog_batch_verifies_identity_without_jd_snapshot(tmp_path, monkeypatch):
    """Exercise the real SQLite and MCP paths with an independent, synthetic catalog."""
    path = tmp_path / "fixture.db"
    monkeypatch.setenv("JD_PHONE_MCP_DB", str(path))
    index = dict(wiki._index(), bindings={}, title_sha256={}, identity_sha256={})
    monkeypatch.setattr(wiki, "_index", lambda: index)
    ids = [f"jd:{i}" for i in range(1, 51)]
    keys = ["redmi-k40", "redmi-k40-gaming"]
    for i, item in enumerate(ids[:-1]):
        index["bindings"][item] = keys[i % 2]
    assert wiki.get_phone_knowledge(item_ids=ids)["unresolved_ids"] == ids
    assert not path.exists()

    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE phones(id TEXT PRIMARY KEY, title TEXT, brand TEXT, specs TEXT, sampled_price_cents INTEGER)")
        for item, key in index["bindings"].items():
            name = index["by_key"][key]["name"]
            title = f"合成样本 {name} {item}"
            brand, chip = "示例品牌", "示例芯片 " + key
            specs = json.dumps({"商品名称": name, "CPU型号": chip})
            index["title_sha256"][item] = hashlib.sha256(title.encode()).hexdigest()
            index["identity_sha256"][item] = hashlib.sha256(json.dumps([brand, name, chip]).encode()).hexdigest()
            db.execute("INSERT INTO phones VALUES (?,?,?,?,?)", (item[3:], title, brand, specs, 12300))
        db.execute("UPDATE phones SET title='不同硬件版本' WHERE id='47'")
        changed = {"商品名称": index["by_key"][keys[1]]["name"], "CPU型号": "其他"}
        db.execute("UPDATE phones SET specs=? WHERE id='48'", (json.dumps(changed),))
        db.execute("UPDATE phones SET brand='其他品牌' WHERE id='49'")
        db.execute("UPDATE phones SET sampled_price_cents=999 WHERE id='1'")
    response = asyncio.run(wiki.call_phone_tool("get_phone_knowledge", {"item_ids": ids}))
    assert response["unresolved_ids"] == ids[46:]
    assert [(m["model_key"], m["item_ids"]) for m in response["models"]] == [
        (keys[0], ids[:46:2]), (keys[1], ids[1:46:2])]
    assert "历史采集价" in response["price_basis"]
    scoped = wiki.get_phone_knowledge(model_keys=keys[:1], item_ids=["2", "1", "jd:1"])
    assert scoped["unresolved_ids"] == ["jd:2"]
    assert [m["item_ids"] for m in scoped["models"]] == [["jd:1"]]


@pytest.mark.skipif(not (wiki.ROOT/"jd-phone-backend/jd-phones.db").exists(),reason="JD snapshot not installed")
def test_live_jd_50_id_batch_and_variants(monkeypatch):
    monkeypatch.delenv("JD_PHONE_MCP_DB", raising=False)
    ids = list(wiki._index()["bindings"]) + ["jd:100014438267","jd:10039292053625"]
    response = asyncio.run(wiki.call_phone_tool("get_phone_knowledge",{"item_ids":ids}))
    assert len(response["models"]) == 20
    assert response["unresolved_ids"] == ids[-2:]
    assert {i for m in response["models"] for i in m["item_ids"]} == set(ids[:-2])
    scoped = wiki.get_phone_knowledge(item_ids=["100021211862","jd:100026797032","jd:100021205488"])
    assert [m["item_ids"] for m in scoped["models"]] == [
        ["jd:100021211862","jd:100021205488"],["jd:100026797032"]]
    assert not wiki.get_phone_knowledge(model_keys=["iqoo-7"],item_ids=["100021211862"])["models"]
    assert not wiki.search_phone_knowledge("游戏",item_ids=["100026797032"])["models"]


@pytest.mark.skipif(not (wiki.ROOT/"jd-phone-backend/jd-phones.db").exists(),reason="JD snapshot not installed")
def test_structured_specs_review_and_changed_variant(tmp_path,monkeypatch):
    src = wiki.ROOT/"jd-phone-backend/jd-phones.db"
    path = tmp_path/"sample.db"
    with sqlite3.connect(src.as_uri()+"?mode=ro",uri=True) as original, sqlite3.connect(path) as copy:
        original.backup(copy)
        ix = wiki._index()
        checked = Counter()
        for raw, title, brand, specs in original.execute("SELECT id,title,brand,specs FROM phones"):
            key = ix["bindings"].get("jd:"+raw)
            if not key:
                continue
            model = ix["by_key"][key]
            norm = wiki._normalize
            names = [norm(model["name"]), *map(norm,model["aliases"])]
            assert any(n in norm(title) for n in names)
            if key.startswith("huawei-"):
                assert "4G" in title and "5G" not in title
            if key=="apple-iphone13":
                assert "A2634" in title and "Pro" not in title
            spec = json.loads(specs)
            chip = spec.get("CPU型号")
            if chip and chip!="其他":
                assert norm(chip)==norm(next(f["value"] for f in model["facts"] if f["field"]=="chip"))
                checked["cpu"] += 1
            checked["all"] += 1
        assert checked == Counter(all=48,cpu=29)
        monkeypatch.setenv("JD_PHONE_MCP_DB",str(path))
        item = "100021211862"
        assert wiki.get_phone_knowledge(item_ids=[item])["models"][0]["model_key"]=="redmi-k40-gaming"
        copy.execute("UPDATE phones SET sampled_price_cents=999 WHERE id=?",(item,))
        copy.commit()
        assert "历史采集价" in wiki.get_phone_knowledge(item_ids=[item])["price_basis"]
        assert wiki.get_phone_knowledge(item_ids=[item])["models"]
        copy.execute("UPDATE phones SET specs=? WHERE id=?",(json.dumps({"CPU型号":"骁龙870"}),item))
        copy.commit()
        assert wiki.get_phone_knowledge(item_ids=[item])["unresolved_ids"]==["jd:"+item]
