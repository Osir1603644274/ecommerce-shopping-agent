"""Project evidence into model inputs, user cards and saved turn receipts."""
from __future__ import annotations
import os
import re
import time
from decimal import Decimal
from .contracts import Decision
from .commerce import enabled as commerce_enabled, publishable_offer
from .telemetry import record_event, save_record
from .context_window import commit_memory, history_view
from .evidence import budget_match
from .budget import explicit_budget_bounds, approximate_budget

def compact_state(state: dict) -> dict:
    return {"query": state["query"], "constraints": state["constraints"],
            "catalog_source": state.get("catalog_source", "local"),
            "budget_yuan": {k.removesuffix("_cents"):v/100 for k,v in (state["constraints"].get("budget") or {}).items() if v is not None},
            **history_view(state), "shown": state.get("shown", []),
            "references": state.get("references", []), "pending_clarification": state.get("pending_clarification")}


def compact_evidence(evidence: dict, budget=None) -> dict:
    result = {}
    for index, (k,v) in enumerate(evidence.items(),1):
        jd = v.get("price_source") == "jd_phone_dataset"
        price = v.get("price_cents")
        card = {**{field: v.get(field) for field in ("id", "title", "brand", "categories",
                "price_source", "match_status", "match_reasons")},
                "purchase_available": bool((v.get("commerce") or {}).get("purchasable")),
                ("sampled_price_cents" if jd else "demo_price_cents"):price,
                ("sampled_price_yuan" if jd else "demo_price_yuan"):price/100 if price is not None else None,
                "display_index":v.get("display_index",index)}
        if v.get("specs"):
            card["specs"] = v["specs"]
        match = budget_match(price, budget)
        if match is not None:
            card["budget_match"] = match
        result[k] = card
    return result


def title_quotes(title):
    parts = re.findall(r"[^\s，,；;。！!【】（）()《》｜|/]+", title)
    return list(dict.fromkeys(part[:48] for part in [*parts, title] if part.strip()))


def read_answer_input(question, plan, state_view, cards):
    """Use a final-answer context when all requested cards are available."""
    if (plan.read_context not in ("product", "requirements") or not 1 <= len(cards) <= 2
            or set(cards) != set(plan.product_ids)):
        return None
    scope = plan.read_context
    if (plan.focus_quote and plan.focus_quote not in question) or re.search(r"刚才|前面|按.{0,5}要求|照.{0,4}要求", question):
        scope = "requirements"
    inputs = {"user": question, "read_context": scope, "evidence": {}}
    for pid, card in cards.items():
        inputs["evidence"][pid] = {key: card[key] for key in (
            "display_index", "title", "brand", "categories", "demo_price_yuan", "sampled_price_yuan",
            "demo_price_cents", "sampled_price_cents", "specs", "budget_match", "price_source",
            "match_reasons") if key in card and card[key] != []}
    if scope == "requirements":
        history = [row["content"] for row in state_view.get("history", []) if row["role"] == "user"]
        context = {key: state_view[key] for key in ("budget_yuan","active_preferences")
                   if state_view.get(key)}
        context["constraints"] = {k:v for k,v in state_view.get("constraints", {}).items() if k != "budget"}
        matched = next((line for line in reversed(history) if plan.focus_quote and plan.focus_quote in line), None)
        context["user_requests"] = [matched] if matched else history[-2:]
        if not matched and state_view.get("history_summary"):
            context["history_summary"] = state_view["history_summary"]
        inputs["requirements"] = context
    elif state_view.get("budget_yuan") and (
            "预算" in question or explicit_budget_bounds(question) or approximate_budget(question) is not None):
        inputs["requirements"] = {"budget_yuan": state_view["budget_yuan"]}
    return inputs


def read_answer_decision(value, cards, budget_yuan=None):
    quotes = value.get("quotes")
    citations = value.get("citations")
    if citations is None and isinstance(quotes,list) and len(quotes) == len(cards):
        citations = [{"id":pid,"quote":quote} for pid,quote in zip(cards, quotes)]
    if (value.get("action") != "answer" or not isinstance(citations,list)
            or {c.get("id") for c in citations if isinstance(c,dict)} != set(cards)):
        raise ValueError("请为每一款所读商品引用实际返回的字段")
    text = value.get("text")
    if not isinstance(text, str):
        raise ValueError("回答正文必须是文字")
    budget_yuan = budget_yuan or {}
    if "预算" in text and not budget_yuan and not any(card.get("budget_match") for card in cards.values()):
        raise ValueError("此次输入没有预算金额，只介绍已知商品资料和本轮演示报价")
    for match in re.finditer(r"(?:预算(?:上限|下限|目标)?(?:为|是)?\s*(\d+(?:\.\d+)?)\s*元|(\d+(?:\.\d+)?)\s*元(?:以内|以下|以上)?(?:的)?预算)", text):
        amount = Decimal(match[1] or match[2])
        if amount not in {Decimal(str(v)) for v in budget_yuan.values() if v is not None}:
            raise ValueError("预算金额只取自本轮传入的用户要求")
    if all(card.get("demo_price_yuan",card.get("sampled_price_yuan")) is None for card in cards.values()) and re.search(
        r"(?:超过|超出|满足|符合|低于|高于).{0,14}预算", text
    ) and not re.search(r"无法|不能确定|待确认|未知.{0,6}是否",text):
        raise ValueError("本轮报价未知，不能判断是否符合预算")
    prices = {card["display_index"]:card.get("demo_price_yuan",card.get("sampled_price_yuan")) for card in cards.values()}
    scoped = set(prices.values())
    for part in re.split(r"(第\s*\d+\s*款)", text):
        index = re.fullmatch(r"第\s*(\d+)\s*款", part)
        if index:
            scoped = {prices.get(int(index[1]))}
            continue
        for match in re.finditer(r"(?:演示价|采集价|报价|售价|价格|标价)\s*(?:为|是|约为|约)?\s*[：:¥￥]?\s*(\d[\d,]*(?:\.\d+)?)\s*元", part):
            amount = Decimal(match[1].replace(",", ""))
            if amount not in {Decimal(str(v)) for v in scoped if v is not None}:
                raise ValueError("商品报价必须与本轮对应商品的演示价一致；缺报价时说明未知")
    return {"action":"answer", "text":value.get("text"),
            "citations":citations}


def display_text(text: str, evidence: dict) -> str:
    for index,(pid,product) in enumerate(evidence.items(),1):
        raw_id=pid.removeprefix("kuaisearch:")
        ordinal=product.get("display_index",index)
        text=re.sub(r"第"+re.escape(raw_id)+r"(款|个|件|台)",lambda m:f"第{ordinal}{m[1]}",text)
    return text


def stopping_answer(evidence: dict) -> Decision:
    if evidence:
        return Decision(action="answer", reason="工具预算已用尽或搜索重复，停止自动检索",
                        text="已展示本轮找到的商品，现有资料未列出的属性仍待确认。",
                        product_ids=list(evidence)[:10],
                        citations=[{"id":pid,"quote":p["title"]} for pid,p in list(evidence.items())[:10]])
    return Decision(action="answer",reason="工具预算已用尽或搜索重复，停止自动检索",
                    text="本轮检索未找到可以据此确认满足要求的商品，暂不继续重复搜索。你可以选择调整条件，我会按你的新要求再查。")


def listing_answer(evidence: dict) -> Decision:
    rows=list(evidence.values())
    matched=sum(p.get('match_status')=='match' for p in rows)
    unknown=len(rows)-matched
    text=f'找到{len(rows)}件候选，{matched}件匹配已知条件。'
    if unknown:text+=f'{unknown}件还有信息待确认。'
    text+=('可以查看商品卡片、继续比较或选择购买。'
           if any((p.get("commerce") or {}).get("purchasable") for p in rows)
           else '可以查看商品卡片或继续比较。')
    if commerce_enabled():text+='卡片价格为本地演示价。'
    return Decision(action='answer',reason='已核对商品卡片，使用确定性计数摘要',text=text,
        citations=[{'id':p['id'],'quote':p['title'][:32]} for p in rows[:2]])


def finish_turn(state, text, directory, action, evidence, started, *, merged, answer_mode="model",
                searches=0, tool_count=0, traces=(), candidate_reuse=None, phases=None, purchase=None,
                skill_name=None, phone_sources=None):
    cards = list(evidence.values())
    jd_catalog = state.get("catalog_source") == "jd_phone_dataset" and purchase is None
    if commerce_enabled() and not jd_catalog:
        cards = [p for p in cards if publishable_offer(p)]
        if action.action == "answer" and state.get("references"):
            unavailable_refs = [p for p in evidence.values() if p["id"] in state["references"]
                                and not publishable_offer(p)]
            if unavailable_refs:
                notices = []
                for p in unavailable_refs:
                    reasons = p.get("match_reasons") or [(p.get("commerce") or {}).get("reason") or "未核验到可购买报价"]
                    notices.append(f'第{p["display_index"]}款暂不可选购（{"、".join(reasons)}）')
                action = action.model_copy(update={"text": action.text.rstrip("。") + "。" + "，".join(notices) + "。"})
    memory_text = f"已展示 {len(cards)} 件商品。" if answer_mode == "cards_only" else action.text
    commit_memory(state, text, memory_text)
    state["history"] = (state.get("history",[]) + [{"role":"user","content":text},
                          {"role":"assistant","content":action.text,"jobId":directory.name}])[-20:]
    result = {"state":state,"decision":action.model_dump(),"products":cards,
              "commerce_mode":"jd_phone_dataset" if jd_catalog else "local_offers_v1" if commerce_enabled() else "read_only_v1",
              "runtime_profile":os.environ.get("SEARCH_AGENT_V2_RUNTIME","legacy"),"merged_update_plan":merged,
              "answer_mode":answer_mode,"searches":searches,"tool_calls":tool_count,"trace":list(traces),
              "context_usage":getattr(phases, "context_usage", None),
              "candidate_reuse":candidate_reuse,"seconds":time.perf_counter()-started,
              "phase_timings":list(getattr(phases,"timings",[])),
              "limited_stages":sorted(getattr(phases,"limited",set()))}
    if purchase is not None:
        result["purchase"] = purchase
    if skill_name:
        result.update(skill_calls=1, loaded_skill=skill_name, phone_sources=phone_sources or [])
        if phone_sources:
            result["products"] = [
                {**p, "wiki_sources":[ref for ref in phone_sources if ref["id"] == p["id"]]}
                for p in cards]
    save_record(directory/"result.json", result)
    record_event(directory,"turn_completed",seconds=result["seconds"],searches=searches,tool_calls=tool_count)
    return result
