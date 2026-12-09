"""Bounded local search; commerce offers are read-only, writes require browser confirmation."""
from __future__ import annotations
import asyncio
import copy
import json
import os
import re
from pathlib import Path
import time
from typing import Callable, Awaitable

from .assets import DATA, Catalog, dump
from . import jd_phones
from .guide_mcp import trace_tools
from .checkpoint import bind_phases, capture_state, jd_read, read_step
from .core import Delta, Decision, apply_delta, final_rank, filter_product, fuse, keep_capacity, norm, validate_citations, reference_ordinals, explicit_budget_bounds
from .commerce import enrich, enabled as commerce_enabled, publishable_offer, unavailable
from .catalog_scope import CatalogUnavailable, catalog_candidates, has_catalog_scope, only_shown
from .iphone_case import is_phone_case
from .latency import MODEL_WORKER_TIMEOUT_SECONDS, OperationTimeout, run_with_timeout
from .telemetry import record_event, save_record, span, retrieval_timer

from .phases import LocalPhases, GPU_QUEUE
from .presentation import (
    compact_state, compact_evidence, display_text, stopping_answer, listing_answer, finish_turn,
    read_answer_input, read_answer_decision,
)


def recall_pool(query: str, traces: list[dict]) -> dict | None:
    for trace in reversed(traces):
        ids = trace.get("rrf_and_addback")
        if (query and trace.get("query") == query and isinstance(ids, list) and 0 < len(ids) <= 320
                and not (trace.get("identity") or {}).get("partial_recall")):
            return {"query": query, "ids": ids}
    return None


async def rank_candidates(phases: LocalPhases, query: str, constraints: dict, ids: list[str], replay_id: str | None,
                          *, reuse_scores: bool = False, source: str = "rrf"):
    directory = getattr(phases, "directory", None)
    fast_retrieval = getattr(phases, "fast_retrieval", False)
    with span(directory,"catalog_read",candidate_ids=len(ids)), retrieval_timer(directory, query, "catalog"):
        catalog = Catalog()
        try:
            resolved = catalog.resolve(constraints)
            candidates = catalog.get(ids)
        finally:
            catalog.close()
    excluded, unverified, eligible = [], [], []
    price_bounds = constraints.get("budget") or {}
    needs_prices = any(price_bounds.get(key) is not None for key in ("min_cents", "max_cents"))
    if fast_retrieval:
        # A product with a known non-price conflict cannot become eligible after a quote.
        with retrieval_timer(directory, query, "prefilter"):
            non_price = {k: v for k, v in constraints.items() if k != "budget"}
            remaining = []
            for product in candidates:
                status, reasons = filter_product(product, non_price, resolved, query=query)
                if status == "conflict":
                    excluded.append({**product, "match_reasons": reasons})
                elif commerce_enabled() and status != "match":
                    unverified.append(product["id"])
                else:
                    remaining.append(product)
            candidates = remaining
    if not fast_retrieval or needs_prices:
        if fast_retrieval and commerce_enabled():
            # Each Java request quotes at most twenty. Bound burst and per-turn
            # work before dispatch, while the full RRF pool stays reusable.
            candidates = candidates[:60]
        with span(directory,"commerce_quote",products=len(candidates)), retrieval_timer(directory, query, "quote"):
            candidates = (await phases.quote(candidates, timeout=6.0)
                          if fast_retrieval else await enrich(candidates))
    elif commerce_enabled():
        candidates = [unavailable(p, "尚未核验本轮报价") for p in candidates]
    with retrieval_timer(directory, query, "filter"):
        for product in candidates:
            status, reasons = filter_product(product, constraints, resolved, query=query)
            product.update(match_status=status, match_reasons=reasons)
            if status == "conflict":
                excluded.append(product)
            elif commerce_enabled() and (status != "match" or (needs_prices or not fast_retrieval) and not publishable_offer(product)):
                unverified.append(product["id"])
            else:
                eligible.append(product)
    # Exact duplicate title+brand+category is presented once; IDs remain auditable.
    with retrieval_timer(directory, query, "dedup"):
        groups = {}
        rank_by_id = {pid: index for index, pid in enumerate(dict.fromkeys(ids))}
        for p in sorted(eligible, key=lambda x: (x["match_status"] != "match", rank_by_id[x["id"]])):
            key = (norm(p["title"]), p["brand_id"], tuple(p["category_ids"]))
            if key in groups:
                groups[key].setdefault("duplicate_ids", []).append(p["id"])
            else:
                groups[key] = p
        eligible = list(groups.values())
    trace = {"resolved_constraints":resolved,
             "filtered": [{"id":p["id"],"reasons":p["match_reasons"]} for p in excluded],
             "counts":{"union":len(ids),"conflicts":len(excluded),"unverified":len(unverified),
                       "eligible_deduplicated":len(eligible)}}
    if not eligible:
        for step in ("colbert", "ce", "din"):
            record_event(directory, "retrieval_step", query=query, step=step, status="skipped", reason="no_candidates")
        return [], trace
    if fast_retrieval:
        trace["candidate_selection"] = source + "_top100"
        record_event(directory, "retrieval_step", query=query, step="colbert", status="skipped", reason=source + "_shortlist")
    else:
        coarse = await phases.run("tool", {"tool":"colbert","query":query,"products":eligible,
                                           "reuse_scores":reuse_scores})
        if len(coarse["scores"]) != len(eligible):
            raise ValueError("ColBERT scores mismatch")
        for p, score in zip(eligible, coarse["scores"]):
            p["colbert_score"] = score
        eligible.sort(key=lambda p: (p["match_status"] != "match", -p["colbert_score"], p["id"]))
        trace["colbert_model"] = coarse["model"]
        trace["counts"]["colbert"] = min(100, len(eligible))
    top100 = eligible[:100]
    if fast_retrieval:
        trace["counts"][source + "_shortlist"] = len(top100)
    request = {"tool":"ce","query":query,"products":top100,"reuse_scores":reuse_scores}
    try:
        ce = await run_with_timeout(lambda: phases.run("tool", request), MODEL_WORKER_TIMEOUT_SECONDS)
        if replay_id:
            request = {"tool":"din","query":query,"products":top100,"replay_id":replay_id}
            try:
                din = await run_with_timeout(lambda: phases.run("tool", request), MODEL_WORKER_TIMEOUT_SECONDS)
            except (OperationTimeout, asyncio.TimeoutError):
                phases.limited_at("din")
                din = {"scores":None,"reason":"tool_timeout"}
        else:
            din = {"scores":None,"reason":"new_user_no_compatible_history"}
            record_event(directory, "retrieval_step", query=query, step="din", status="skipped", reason="no_history")
        with retrieval_timer(directory, query, "final_rank"):
            ranked = final_rank(top100, ce["scores"], din["scores"])
        trace.update(ce_model=ce["model"], din={k:v for k,v in din.items() if k != "scores"})
    except (OperationTimeout, asyncio.TimeoutError):
        phases.limited_at("ce")
        ranked = top100
        trace["ranking_fallback"] = source + "_order"
        record_event(directory, "retrieval_step", query=query, step=source + "_fallback", status="fallback")
    from .context_window import preferred_order
    terms = getattr(phases, "preferences", [])
    if terms:
        trace["before_preference_order"] = [p["id"] for p in ranked]
        ranked = preferred_order(ranked, terms)
        trace["active_preferences"] = terms
    if fast_retrieval and not needs_prices and commerce_enabled():
        shortlist = [p for p in ranked if p["match_status"] == "match"][:20]
        with span(directory, "commerce_quote", products=len(shortlist)), retrieval_timer(directory, query, "quote"):
            offers = {p["id"]: p for p in await phases.quote(shortlist, timeout=6.0)}
        ranked = [offers.get(p["id"], p) for p in ranked]
    trace["ranked100"] = ranked
    visible = [p for p in ranked if publishable_offer(p)][:10] if commerce_enabled() else ranked[:10]
    trace["counts"].update(final=len(visible))
    return visible, trace


async def search(phases: LocalPhases, query: str, constraints: dict, prior_ids: list[str], replay_id: str | None):
    directory = getattr(phases, "directory", None)
    if commerce_enabled() and has_catalog_scope(constraints):
        with span(directory, "catalog_scope", query=query), retrieval_timer(directory, query, "catalog_scope") as timing:
            ids, fields, partial = await read_step("local.filter", [query, constraints],
                                                  lambda: catalog_candidates(query, constraints))
            if partial:
                timing["status"] = "partial"
        products, trace = await rank_candidates(phases, query, constraints, ids, replay_id, source="catalog")
        trace.update(query=query, scope="catalog", catalog_fields=fields, candidate_ids=ids, partial_scope=partial)
        return products, ids, trace
    with retrieval_timer(directory, query, "recall_wall") as timing:
        recalled = (await phases.recall(query) if getattr(phases, "fast_retrieval", False)
                    else await phases.run("tool", {"tool": "recall", "query": query}))
        if recalled["identity"].get("partial_recall"):
            timing["status"] = "partial"
    with retrieval_timer(directory, query, "rrf"):
        routes = recalled["routes"]
        ids, added = fuse([routes["bm25"], routes["dpr"]])
        union = list(dict.fromkeys(ids + prior_ids))
    products, trace = await rank_candidates(phases, query, constraints, union, replay_id)
    trace.update(query=query, routes=routes, identity=recalled["identity"], rrf_and_addback=ids,
                 addback=added, prior_pool_count=len(prior_ids))
    trace["counts"].update(bm25=len(routes["bm25"]), dpr=len(routes["dpr"]), rrf_addback=len(ids))
    return products, union, trace


@trace_tools
async def run_turn(state: dict, text: str, directory: Path, progress, replay_id: str | None = None,
                   *, fast_retrieval=False) -> dict:
    started = time.perf_counter()
    phases = LocalPhases(directory, progress)
    bind_phases(phases)
    save_record(directory/"turn.input.json",{"user":text,"prior_state":state,"replay_id":replay_id,
                "runtime_profile":os.environ.get("SEARCH_AGENT_V2_RUNTIME","legacy"),
                "merged_update_plan":os.environ.get("SEARCH_AGENT_V2_MERGE_CALLS")=="true"})
    record_event(directory,"turn_started")
    old = copy.deepcopy(state)
    old.pop("_preference_scope", None)
    model_state = compact_state
    merged = os.environ.get("SEARCH_AGENT_V2_MERGE_CALLS") == "true"
    if fast_retrieval:
        phases.fast_retrieval = True
        if re.fullmatch(r"(?:(?:嗨|哈喽)[\s，,]+)?(?:你好(?:呀|啊|哦)?|您好|嗨|哈喽|hello|hi)[\s。！!～~]*",
                        text.strip(), re.I):
            direct = Decision(action="answer", text="你好！想找什么商品？")
            record_event(directory, "direct_reply", action=direct.action, reason="命中问候规则，直接回复")
            return finish_turn(old, text, directory, direct, {}, started, merged=merged,
                               answer_mode="direct_reply", phases=phases)

    def update(value):
        return apply_delta(old, Delta.model_validate(value), text)

    update_input = {"user": text, "state": model_state(old)}
    joint_decision = None
    if merged:
        def joint(value):
            proposed = Decision.model_validate(value["decision"])
            delta = dict(value["update"])
            if proposed.tool == "jd.search_phones":
                # Some planners repeat the identical category object. Conflicting edits still fail validation.
                changes = delta.get("changes") or []
                if changes:
                    delta["changes"] = [c for i,c in enumerate(changes) if c not in changes[:i] and not (
                        isinstance(c, dict) and c.get("field") == "brand" and c.get("op","set") == "set"
                        and not old["constraints"].get("brand") and c.get("value") in
                        ({"include":[]}, {"exclude":[]}, {"include":[], "exclude":[]}))]
                if not old.get("query") and not delta.get("query") and "手机" in text:
                    delta["query"] = proposed.title_keyword or "手机"
            # A source switch can put the literal new item in decision.search_query.
            # Pass it through the regular requirement validator before committing it.
            if (proposed.action == "search" and (proposed.tool == "jd.search_phones") != (old.get("catalog_source") == jd_phones.SOURCE) and not delta.get("query")
                    and proposed.search_query and proposed.search_query in text
                    and not (old.get("query") and proposed.tool == "jd.search_phones"
                             and proposed.search_query == old["constraints"].get("category"))):
                delta["query"] = proposed.search_query
            if proposed.action == "read_products":
                ordinals = reference_ordinals(text)
                shown = old.get("shown", [])
                if ordinals and all(1 <= i <= len(shown) for i in ordinals) and (
                        proposed.product_ids == [shown[i-1] for i in ordinals]):
                    delta["references"] = ordinals
            bounds = explicit_budget_bounds(text)
            if bounds.get("min_cents", 0) > bounds.get("max_cents", 10**18):
                if proposed.action != "clarify" or value["update"]:
                    raise ValueError("本轮预算下限超过上限，保持原需求并追问预算范围")
            return update(delta), proposed

        # Trim product evidence for explicit comparisons without setting any references in state.
        shown = old.get("shown", [])
        ids = {shown[i-1] for i in reference_ordinals(text) if 1 <= i <= len(shown)}
        cards = {pid: card for pid, card in old["evidence"].items() if not ids or pid in ids}
        state, joint_decision = await phases.llm("update_plan", {
            **update_input, "evidence": compact_evidence(cards,old["constraints"].get("budget"))}, joint)
    else:
        state = await phases.llm("update", update_input, update)
    from .context_window import working_memory, preferences
    phases.preferences = preferences(working_memory(state)["preferences"], text)
    capture_state(state)
    evidence = copy.deepcopy(state.get("evidence", {}))
    shown_order={pid:i for i,pid in enumerate(state.get("shown",[]),1)}
    for pid,p in evidence.items():
        if pid in shown_order:p["display_index"]=shown_order[pid]
    if state.get("references"):
        evidence={pid:p for pid,p in evidence.items() if pid in state["references"]}
    # Reverify local IDs in the local catalog only.
    if evidence and state.get("catalog_source") != jd_phones.SOURCE:
        catalog = Catalog()
        try:
            resolved = catalog.resolve(state["constraints"])
            for p in evidence.values():
                status, reasons = filter_product(p,state["constraints"],resolved,query=state["query"])
                p.update(match_status=status,match_reasons=reasons)
            evidence = {k:v for k,v in evidence.items() if v["match_status"] != "conflict"}
        finally:
            catalog.close()
    evaluating = False
    tool_count = 0
    read_ids = set()
    completed_tool = None
    result_limit = jd_phones.requested_limit(text)
    compatibility = state["constraints"].get("compatibility") or {}
    active_apple_case = compatibility.get("brand") == "苹果" and is_phone_case(state["query"])
    if not active_apple_case or compatibility.get("model"):
        state.pop("pending_clarification", None)

    def decision(value):
        d = Decision.model_validate(value)
        if not evaluating and d.tool in ("jd.search_phones", "jd.get_phone"):
            from .skills import needs_test_evidence, REGISTRY
            if REGISTRY and d.tool == "jd.get_phone" and needs_test_evidence(text) and not d.load_skill:
                raise ValueError("实测问题需要机型证据，请随京东工具选择 load_skill，或向用户澄清。")
            if d.load_skill and len(d.product_ids or []) > 3:
                raise ValueError("需要为机型资料查询保留一次工具调用。请先澄清最多三款要比较的商品。")
        if d.action == "answer" and not evidence and jd_phones.SOURCE_WORD.search(text) and "手机" in text:
            from .skills import simple_availability
            if simple_availability(text):
                raise ValueError("尚无京东商品证据，请先选择 jd.search_phones 核对目录。")
        if (not evaluating and old_query and (changed_fields & {"budget", "brand", "category"} or shown_scope)
                and not reference_ordinals(text) and d.action in ("answer", "read_products")
                and not re.search(r"介绍|对比|比较|为什么|多少[钱元]|多少钱",text)):
            raise ValueError("用户已修改筛选条件，请使用当前需求选择搜索工具")
        if evaluating and d.action == "search":
            if tool_count >= 4:
                raise ValueError("工具次数已用完，请根据现有资料回答")
            if (d.tool == "jd.search_phones") != (state.get("catalog_source") == jd_phones.SOURCE):
                raise ValueError("补充检索须沿用本次已选择的商品来源")
        if d.tool == "jd.search_phones":
            if not jd_phones.available_for_search(state, text):
                raise ValueError("当前需求没有指定京东，也没有正在使用的京东来源。请按当前需求重新选工具。")
            jd_phones.search_args(jd_phones.catalog_query(d, state["query"]), state["constraints"])
        if d.action == "search" and not ((d.search_query or state["query"]) if evaluating else state["query"]).strip():
            raise ValueError("当前没有非空商品检索词，不能search。若本轮只是问候请直接answer；确需购物目标时才clarify。")
        if d.action == "read_products":
            ids = d.product_ids
            if evaluating and result_limit and len(ids) > result_limit:
                raise ValueError("一次选取的详情商品数超过用户要求的款数")
            allowed = set(evidence) if evaluating else set(state.get("shown", [])) | set(state.get("references", []))
            if not ids or len(set(ids)) != len(ids) or not set(ids) <= allowed:
                raise ValueError("读取商品须选择已展示或本次搜索返回的有效商品 ID")
            if not evaluating and state.get("references") and ids != state["references"]:
                raise ValueError("读取 ID 须与用户明确指代的商品一致")
            if any(pid.startswith("jd:") != (d.tool == "jd.get_phone") for pid in ids):
                raise ValueError("详情工具与候选 ID 的来源不符，请重新选工具")
            if read_ids.intersection(ids) or tool_count + (len(ids) if d.tool == "jd.get_phone" else 1) > 4:
                raise ValueError("该商品已经读取或剩余调用次数不足，请使用已取得的资料")
            d.text = ""
            d.citations = []
            # A previously shown product may now conflict with a changed budget.
            # It remains readable for comparison, but is not a current match.
            validate_citations(d.model_copy(update={"product_ids":[]}), evidence)
        else:
            validate_citations(d, evidence)
            from .facts import validate_facts
            validate_facts(d,evidence,text,state["constraints"].get("budget"))
        if d.action in ("answer","clarify") and not d.text.strip():
            raise ValueError("回答/追问正文不能为空")
        if d.action == "clarify" and not any(token in d.text for token in ("？","?","请问","请告诉","请补充","请提供","请确认","能否","是否")):
            raise ValueError("clarify必须询问用户必要信息；仅说明无法确认属于answer")
        if evaluating and d.action == "answer" and evidence and not d.citations:
            raise ValueError("回答商品问题须引用标题、规格或对应来源的价格字段")
        d.text=display_text(d.text,evidence)
        requested_indices={shown_order[pid] for pid in state.get('references',[]) if pid in shown_order}
        if requested_indices and d.action=='answer' and set(reference_ordinals(d.text))-requested_indices:
            raise ValueError('本轮只比较用户明确指定的商品，不得混入其他展示序号')
        effective_query = (d.search_query or state["query"]) if evaluating else state["query"]
        if d.tool == "jd.search_phones":
            effective_query = jd_phones.catalog_query(d, state["query"])
        rules = {"search": "检索词非空", "read_products": "商品 ID 在已展示或已引用的范围内",
                 "answer": "回答正文非空", "clarify": "正文包含澄清问题"}
        record_event(directory, "action_allowed", action=d.action, tool=d.tool, reason=rules[d.action],
                     query=effective_query if d.action == "search" else None,
                     product_ids=d.product_ids if d.action == "read_products" else [])
        return d
    payload = {"user":text,"state":model_state(state),"evidence":compact_evidence(evidence,state["constraints"].get("budget"))}
    old_query, query = old["query"], state["query"]
    previous, current = old["constraints"], state["constraints"]
    changed_fields = {field for field in previous.keys() | current.keys() if previous.get(field) != current.get(field)}
    filter_only = bool(old_query and norm(query) == norm(old_query)
                       and changed_fields and changed_fields <= {"budget", "brand", "condition"})
    if filter_only:
        state["query"] = query = old_query
    pool = state.get("_recall_pool")
    shown_scope = only_shown(text)
    full_scope = commerce_enabled() and has_catalog_scope(current)
    catalog_change = commerce_enabled() and bool(changed_fields & {"budget", "brand", "category"})
    reuse_pool = pool if (not (full_scope or shown_scope or catalog_change) and filter_only and not state.get("references") and pool and pool["query"] == query
                          and not pool.get("account_terms")) else None
    if joint_decision is not None:
        try:
            action = decision(joint_decision.model_dump())
        except (ValueError,TypeError,KeyError) as exc:
            record_event(directory,"decision_replanned",error=str(exc)[:1000],
                         action=joint_decision.action, query=state["query"])
            action = await phases.llm("plan", {**payload,"invalid_output":joint_decision.model_dump(),
                "validation_error":str(exc),"repair_instruction":"按更新后的证据重新选择动作"}, decision)
    else:
        action = await phases.llm("plan", payload, decision)
    traces, queries = [], set()
    answer_mode = "model"
    guide, phone_sources = None, []
    if action.load_skill:
        from .phone_selection import load_guide
        try:
            guide = load_guide(action.load_skill, directory)
        except (OSError, ValueError) as exc:
            record_event(directory, "skill_load_failed", reason=type(exc).__name__)
            action = Decision(action="answer", text="手机选购指南暂时无法读取，本轮无法核验推荐依据，请稍后重试。")
            answer_mode = "phone_unavailable"
    search_constraints = state["constraints"]
    candidate_reuse = None
    if action.action == "clarify" and active_apple_case and not compatibility.get("model"):
        state["pending_clarification"] = "compatibility.model"
    elif action.action == "search":
        state.pop("pending_clarification", None)

    def count_dispatch():
        nonlocal tool_count
        if tool_count >= 4:
            raise ValueError("本轮工具调用次数已用完")
        tool_count += 1

    def bounded_answer(*, incomplete_search=False):
        if evidence:
            if state.get("catalog_source") == jd_phones.SOURCE or completed_tool and completed_tool["name"] == "read_products":
                from .facts import extractive_answer
                return decision(extractive_answer(evidence).model_dump()), "deadline_extractive"
            return listing_answer(evidence), "verified_card_summary"
        if incomplete_search:
            return (Decision(action="answer", text="需求已记下，本轮未及时完成检索。可以说“继续找”再试。"),
                    "deadline_notice")
        if {"commerce_quote", "commerce_service"} & getattr(phases, "limited", set()):
            return (Decision(action="answer", text="本轮报价暂未核验完成。可以稍后说“继续找”，我会再查。"),
                    "quote_unavailable")
        requirement = "全新且可购买的商品" if current.get("condition") == "new" else "符合条件的商品"
        return (Decision(action="answer", text=f"在本轮已检索的候选里，暂未核验到{requirement}。"),
                "verified_empty_summary")

    while action.action in ("search", "read_products"):
        if tool_count >= 4:
            action = stopping_answer(evidence); break
        if action.action == "search":
            # The updater owns the first query; the planner selects a tool, not
            # a second rewrite that restores price text or loses requirements.
            jd_search = action.tool == "jd.search_phones"
            if jd_search != (state.get("catalog_source") == jd_phones.SOURCE):
                jd_phones.clear_candidates(state)
                evidence, shown_order = {}, {}
                shown_scope, reuse_pool = False, None
            if jd_search:
                state["catalog_source"] = jd_phones.SOURCE
            else:
                state.pop("catalog_source",None)
            if jd_search:
                query = jd_phones.catalog_query(action, state["query"]).strip()
            else:
                query = ((action.search_query or state["query"]) if evaluating else state["query"]).strip()
            if evaluating:
                query = keep_capacity(query, state["query"])
            if not query:
                raise ValueError("搜索词为空，未执行检索")
            if not jd_search:
                count_dispatch()
            # Only this search attempt's quote failures can stop it.
            getattr(phases, "limited", set()).difference_update({"commerce_quote", "commerce_service"})
            if jd_search:
                queries.add(norm(query))
                try:
                    products = await jd_read(jd_phones.execute, action, query, search_constraints, shown_order, directory,
                                                       tool_count, count_dispatch, shown_only=shown_scope,
                                                       limit=50 if guide else result_limit)
                except Exception as exc:
                    record_event(directory,"jd_tool_failed",tool=action.tool,error=type(exc).__name__)
                    evidence = {}
                    action = Decision(action="answer",text="京东手机目录暂时无法读取，请稍后再试。")
                    answer_mode = "catalog_unavailable"
                    break
                traces.append({"query":query,"scope":jd_phones.SOURCE,"counts":{"final":len(products)}})
            elif shown_scope:
                ids = list(old.get("shown", []))
                with span(directory, "shown_scope", products=len(ids), query=query):
                    products, trace = await rank_candidates(phases, query, search_constraints, ids, replay_id, source="shown")
                trace.update(query=query, scope="shown", candidate_ids=ids)
                traces.append(trace)
                queries.add(norm(query))
            elif reuse_pool and not evaluating:
                record_event(directory, "retrieval_step", query=query, step="candidate_pool", status="cached")
                products, reuse_trace = await rank_candidates(phases, query, state["constraints"], reuse_pool["ids"], replay_id,
                                                    reuse_scores=True)
                candidate_reuse = {"query": query, "count": len(reuse_pool["ids"])}
                if "before_preference_order" in reuse_trace:
                    candidate_reuse["before_preference_order"] = reuse_trace["before_preference_order"]
                    candidate_reuse["active_preferences"] = reuse_trace["active_preferences"]
                record_event(directory, "candidate_pool_reused", query=query, products=candidate_reuse["count"],
                             counts=reuse_trace.get("counts", {}))
            else:
                queries.add(norm(query))
                try:
                    products, _, trace = await search(phases,query,search_constraints,[],replay_id)
                except CatalogUnavailable:
                    phases.limited_at("commerce_service")
                    evidence = {}
                    action = Decision(action="answer", text="商品目录暂时无法读取，请稍后再试。")
                    answer_mode = "catalog_unavailable"
                    break
                except (OperationTimeout, asyncio.TimeoutError):
                    phases.limited_at("search")
                    if not evaluating:
                        evidence = {}
                    action, answer_mode = bounded_answer(incomplete_search=True)
                    break
                traces.append(trace)
            if guide and jd_search and products and tool_count < 4:
                from .phone_selection import compare_phones
                action, products, phone_sources, answer_mode = await compare_phones(
                    phases, directory, text, products, guide, search=True,
                    limit=min(10, result_limit or 10), count_dispatch=count_dispatch)
                evidence = {p["id"]: p for p in products}
                state["references"] = []
                traces[-1]["counts"].update(candidates=traces[-1]["counts"]["final"], final=len(products))
                break
            if result_limit:
                products = products[:result_limit]
            for index, product in enumerate(products, 1):
                product["display_index"] = index
            evidence = {p["id"]: p for p in products}
            state["references"] = []
            if evidence and jd_search:
                action = Decision(action="answer", text=jd_phones.listing_summary(evidence))
                answer_mode = "verified_card_summary"
            elif evidence:
                action = Decision(action="answer", reason="直接展示商品卡片")
                answer_mode = "cards_only"
            elif shown_scope and not ({"commerce_quote", "commerce_service"} & getattr(phases, "limited", set())):
                action = Decision(action="answer", text="刚才展示的商品里，没有核验到符合当前条件的款式。")
                answer_mode = "verified_empty_summary"
            elif jd_search:
                args = jd_phones.search_args(query, search_constraints)
                action = Decision(action="answer", text=jd_phones.empty_summary(args))
                answer_mode = "verified_empty_summary"
            else:
                action, answer_mode = bounded_answer()
            record_event(directory, "listing_cards" if answer_mode == "cards_only" else "listing_summary",
                         products=len(evidence), reason=action.reason or action.text, model_evaluation_skipped=True)
            break
        else:
            read_ids.update(action.product_ids)
            if action.tool == "jd.get_phone":
                try:
                    products = await jd_read(jd_phones.execute, action, state["query"], current, shown_order, directory,
                                                       tool_count, count_dispatch)
                except Exception as exc:
                    record_event(directory,"jd_tool_failed",tool=action.tool,error=type(exc).__name__)
                    action = Decision(action="answer",text="本轮未能读取京东商品详情，所问规格待确认。")
                    answer_mode = "catalog_unavailable"
                    break
            else:
                tool_count += 1
                catalog = Catalog()
                try:
                    record_event(directory, "read_products_started", product_ids=action.product_ids, invocation=tool_count)
                    products = catalog.get(action.product_ids)
                    resolved = catalog.resolve(current)
                finally:
                    catalog.close()
                products = (await phases.quote(products, timeout=1.05)
                            if fast_retrieval else await enrich(products))
                for p in products:
                    status,reasons = filter_product(p,current,resolved,query=state["query"])
                    p.update(match_status=status,match_reasons=reasons)
                    if p["id"] in shown_order:p["display_index"]=shown_order[p["id"]]
                if not state.get("references"):
                    products=[p for p in products if p["match_status"]!='conflict']
            evidence = {p["id"]:p for p in products}
            completed_tool={"name":"read_products","tool":action.tool,"product_ids":action.product_ids}
            dump(directory/f"tool-{tool_count}-read-products.json",{"request":completed_tool,"products":products})
            if guide and action.tool == "jd.get_phone" and products and tool_count < 4:
                from .phone_selection import compare_phones
                action, products, phone_sources, answer_mode = await compare_phones(
                    phases, directory, text, products, guide, search=False,
                    limit=len(products), count_dispatch=count_dispatch)
                evidence = {p["id"]: p for p in products}
                break
            if action.read_context == "task":
                candidates = state.get("evidence", {})
                evidence = {**{pid:p for pid,p in candidates.items() if pid in shown_order}, **evidence}
        evaluating = True
        evaluation = {"user":text,"state":{**model_state(state), "shown": list(shown_order)},
                    "evidence":compact_evidence(evidence,current.get("budget")),"completed_tool":completed_tool,
                    "remaining_searches":1,"remaining_tools":4-tool_count,"already_read_ids":sorted(read_ids)}
        if result_limit:
            evaluation["requested_count"] = result_limit
        if not evidence and {"commerce_quote", "commerce_service"} & getattr(phases, "limited", set()):
            action, answer_mode = bounded_answer()
            break
        try:
            compact_read = read_answer_input(text, action, evaluation["state"], evaluation["evidence"])
            if compact_read:
                def validate_read(value):
                    return decision(read_answer_decision(value, compact_read["evidence"],
                                    compact_read.get("requirements", {}).get("budget_yuan")))
                action = await phases.llm("evaluate", compact_read, validate_read)
            else:
                action = await phases.llm("evaluate", evaluation, decision)
            record_event(directory, "evidence_decision", tool=completed_tool["name"], action=action.action,
                         search_query=jd_phones.catalog_query(action, state["query"])
                         if action.tool == "jd.search_phones" else action.search_query, reason=action.reason)
        except (OperationTimeout, asyncio.TimeoutError):
            phases.limited_at("evaluate")
            action, answer_mode = bounded_answer()
            break
        except ValueError:
            record_event(directory, "evidence_evaluation_fallback", tool=completed_tool["name"])
            action, answer_mode = bounded_answer()
            if answer_mode == "deadline_extractive":
                answer_mode = "extractive_fallback"
            break
    if (re.search(r'(?:帮我|替我|直接|我要|给我).{0,8}(?:付款|支付|下单|购买|买)',text)
            and not re.search(r'不要|不买|不付款|先不|别|要不要|能不能|可不可以',text)
            and len(state.get('references',[]))==1):
        target=evidence.get(state['references'][0])
        if target and publishable_offer(target):
            action=Decision(action='answer',reason='通过页面确认交易',
                text=f'请点击第{target["display_index"]}款的“选择并购买”，核对商品和本地演示价后确认下单，再确认模拟支付。',
                citations=[{'id':target['id'],'quote':target['title'][:40]}])
            answer_mode='transaction_guidance'
            record_event(directory,'transaction_guidance',automatic_write=False,product_id=target['id'])
    validate_citations(action,evidence)
    if action.reason=='事实校验失败，使用原文答复' and answer_mode=='model':answer_mode='extractive_fallback'
    state["evidence"] = ({**state.get("evidence", {}), **evidence} if read_ids and not queries else evidence)
    if queries or candidate_reuse or not state.get("shown"):
        state["shown"] = list(evidence)
    pool = recall_pool(state["query"], traces)
    previous_pool = state.pop("_recall_pool", None)
    if not (shown_scope or full_scope):
        pool = pool or previous_pool
    if pool and pool["query"] == state["query"]:
        state["_recall_pool"] = pool
    return finish_turn(state, text, directory, action, evidence, started, merged=merged, answer_mode=answer_mode,
                       searches=len(queries), tool_count=tool_count, traces=traces, candidate_reuse=candidate_reuse,
                       phases=phases, skill_name=guide["name"] if guide else None, phone_sources=phone_sources)
