"""Evidence-bound phone comparisons. The model selects IDs, not unsourced prose."""
import asyncio
import re
from urllib.parse import urlsplit

from .contracts import Decision
from .skills import load_skill, validate_phone_compare
from .telemetry import save_record, span, record_event


LABELS = {"gaming_fps":"游戏帧率", "surface_temperature":"机身温度", "battery_test":"续航实测",
          "chip":"处理器", "battery":"电池", "refresh_rate":"刷新率"}
SOURCES = {"official_spec":"官方规格", "press_spec":"公开规格", "independent_test":"第三方实测",
           "manufacturer_claim":"厂商宣称"}
TESTS = {"gaming_fps", "surface_temperature", "battery_test"}
GAMING = re.compile("游戏|电竞|王者|原神|和平精英|吃鸡")


def requested_game(question):
    return next((g for g in ("原神", "王者", "和平精英") if g in question),
                "和平精英" if "吃鸡" in question else "")


def load_guide(name, directory):
    with span(directory, "load_skill", query=name):
        guide = {"name": name, "content": load_skill(name)}
        save_record(directory/"loaded-skill.json", guide)
        return guide


def selected_facts(question, products, knowledge):
    heat = bool(re.search(r"发热|温度|散热|烫", question))
    game = requested_game(question)
    if re.search("拍照|摄影|长焦|自拍|相机", question) and not (heat or GAMING.search(question)):
        return [], {}
    fields = (["surface_temperature", "gaming_fps", "chip"] if heat else
              ["gaming_fps", "chip", "refresh_rate", "battery", "surface_temperature"]
              if GAMING.search(question) else
              ["battery_test", "battery", "chip", "refresh_rate", "gaming_fps"])
    unknown = set(knowledge.get("unresolved_ids", []))
    by_id = {}
    for m in knowledge["models"]:
        for pid in m["item_ids"]:
            if pid in by_id and by_id[pid]["model_key"] != m["model_key"]:
                unknown.add(pid)
            by_id[pid] = m
    candidates, sources, seen = [], {}, set()
    for p in products:
        pid = p["id"]
        m = by_id.get(pid)
        if (not m or pid in unknown or p.get("match_status") != "match" or m["model_key"] in seen
                or type(p.get("price_cents")) is not int or p["price_cents"] < 0):
            continue
        facts = []
        for field in fields:
            for fact in m["facts"]:
                if fact["field"] != field or not fact.get("value") or fact.get("authority") not in SOURCES:
                    continue
                if field in TESTS and (fact["authority"] != "independent_test" or not fact.get("conditions")):
                    continue
                if game and field in TESTS and game not in fact["conditions"]:
                    continue
                src = urlsplit(fact.get("source_url") or "")
                if src.scheme not in ("https", "http") or not src.hostname:
                    continue
                eid = f"e{len(sources)+1}"
                sources[eid] = {**fact, "id":pid, "model_key":m["model_key"], "name":m["name"]}
                facts.append({"evidence_id":eid, **{k:fact.get(k) for k in ("field","value","authority","conditions")}})
                break
            if len(facts) == 3:
                break
        if facts:
            seen.add(m["model_key"])
            candidates.append({**{k:p[k] for k in ("id","display_index")},
                               "price_yuan":p["price_cents"]/100,
                               "title":p["title"][:90], "model_key":m["model_key"], "facts":facts})
    candidates.sort(key=lambda row: fields.index(row["facts"][0]["field"]))
    return candidates[:6], sources


def render(question, selection, sources, products, *, search, limit):
    picks = selection["picks"][:limit]
    heat = bool(re.search("散热|温度|发热|烫",question))
    gaming = bool(GAMING.search(question))
    if heat and re.search("最好|最强|哪|更|比较|对比|最低|最高|排名", question):
        # This corpus has no certified cross-device, matched-protocol test group.
        picks = []
    cards = {p["id"]:p for p in products}
    if not picks:
        message = ("缺少同一游戏、画质、时长和环境温度下的可比实测，无法判断哪款散热最好。"
                   if heat else "现有机型资料不足以支持这次推荐，暂时只能确认商品标题和京东历史采集价。")
        return Decision(action="answer", text=message), products[:limit], [], "phone_insufficient"
    if search:
        chosen = [r["id"] for r in picks]
        order = chosen + [pid for pid in cards if pid not in chosen]
        products = [{**cards[pid], "display_index":i} for i,pid in enumerate(order[:limit],1)]
        cards = {p["id"]:p for p in products}
    lines, used, citations = [], [], []
    for pick in picks:
        product = cards[pick["id"]]
        refs = [sources[e] for e in pick["evidence_ids"]]
        if any(r["id"] != product["id"] for r in refs):
            raise ValueError("手机引用与商品不一致")
        details = []
        for ref in refs:
            line = f'{LABELS[ref["field"]]} {ref["value"]}（{SOURCES[ref["authority"]]}）'
            if ref["field"] in TESTS:
                line += f'，测试条件为{ref["conditions"]}'
            details.append(line)
        lines.append(f'第{product["display_index"]}款 {refs[0]["name"]}，京东历史采集价 {product["price_cents"]/100:g} 元。'
                     + "。".join(details) + "。")
        citations.append({"id":product["id"], "quote":product["title"][:40]})
        used.extend(refs)
    if gaming and not any(r["field"]=="gaming_fps" for r in used):
        lines.append("这些规格只能用于初筛，无法确认实际游戏帧率和持续表现。")
    if len({r["conditions"] for r in used if r["field"]=="gaming_fps"}) > 1:
        lines.append("各机型的测试条件不同，不能直接按帧率排名。")
    return Decision(action="answer", text="\n".join(lines), citations=citations), products, used, "phone_compare"


async def compare_phones(phases, directory, question, products, guide, *, search, limit, count_dispatch):
    from .checkpoint import read_step
    args = {"item_ids":[p["id"] for p in products]}
    count_dispatch()

    async def lookup():
        from .phone_wiki import call_phone_tool
        with span(directory, "get_phone_knowledge", products=len(products)):
            async with asyncio.timeout(10):
                return await call_phone_tool("get_phone_knowledge", args)

    empty = {"picks":[], "comparison":"insufficient"}
    try:
        knowledge = await read_step("phone.wiki", args, lookup)
        save_record(directory/"phone-wiki.json", {"tool":"get_phone_knowledge", "arguments":args, "result":knowledge})
        eligible, sources = selected_facts(question, products, knowledge)
    except (ImportError, OSError, TimeoutError, ValueError, TypeError, KeyError, RuntimeError) as error:
        record_event(directory, "phone_knowledge_failed", reason=type(error).__name__)
        return (Decision(action="answer", text="手机资料暂时无法核验，以下仅展示京东历史商品信息。"),
                products[:limit], [], "phone_unavailable")
    task = "从预算内商品选出有证据的备选，优先覆盖不同机型" if search else "根据所指商品的证据回答追问"
    if search and GAMING.search(question):
        game = requested_game(question)
        tested = [p for p in eligible if any(f["field"]=="gaming_fps" and game in f["conditions"]
                                             for f in p["facts"])]
        if game:
            eligible = tested
        if tested and not re.search("排名|最高|最低|最快|最好|散热|发热", question):
            eligible = tested
            count = min(3, limit, len(tested))
            task = f"用户希望选购游戏手机，以下所有机型均有游戏实测。请选择{count}款备选并引用各自的实际帧率，用户没有要求跑分排名。"
    payload = {"user":question, "loaded_skill":guide, "products":eligible, "task":task}
    if not eligible:
        return render(question, empty, {}, products, search=search, limit=limit)
    try:
        choice = await phases.llm("phone_compare", payload, lambda v:validate_phone_compare(v, payload))
        return render(question, choice, sources, products, search=search, limit=limit)
    except (TimeoutError, ValueError) as error:
        record_event(directory, "phone_comparison_failed", reason=type(error).__name__)
        return render(question, empty, {}, products, search=search, limit=limit)
