"""Requirement grounding and state transitions."""
from __future__ import annotations
import copy
import re
from .language import norm, _CAPACITY, _CAPACITY_PHRASE
from .contracts import Budget, Brand, Compatibility, Constraints, Change, Delta
from .budget import quoted_amounts, explicit_budget_bounds, approximate_budget, validate_budget_change, _committed_price_text
from .product_rules import CATALOG_TYPES, _volumes_ml
from .iphone_case import apple_case_request, apple_is_accessory_brand, case_query, is_phone_case, mentioned_models


def fresh_state() -> dict:
    return {"query": "", "constraints": {}, "history": [], "shown": [], "evidence": {}, "revision": 0}



_ORDINALS = {"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
_REFERENCE = re.compile(
    r"第(?P<single>\d+|[一二三四五六七八九十])(?:(?:个|款|件|台)|(?=\s*(?:和|与|、|，|,|及|跟|$)))"
    r"|前\s*(?P<count>10|[1-9一二两三四五六七八九十])\s*(?:款|台|件|部|个)")


def _shown_prefix(text: str, match) -> bool:
    before, after = text[:match.start()].rstrip(), text[match.end():]
    # A new ranking request ("推荐前三款") does not refer to displayed products.
    if re.search(r"(?:排名|排行|销量|最便宜|最贵|搜索|推荐|找|选出|列出|给我)\s*$", before):
        return False
    return bool(re.search(r"(?:刚才|刚刚|之前|上轮|上次|前面|上述|上面|这批|这些|其中|已展示|已推荐|推荐的|展示的|对比|比较|介绍|看看|分析|说说|只看)[^。！？!?]{0,20}$", before)
                or not before and re.search(r"哪|谁|相比|区别|对比|比较|怎么样|如何", after))


def reference_ordinals(text: str) -> list[int]:
    result = []
    for match in _REFERENCE.finditer(text):
        raw = match["single"] or match["count"]
        n = int(raw) if raw.isdigit() else _ORDINALS[raw]
        if match["single"]:
            result.append(n)
        elif _shown_prefix(text, match):
            result.extend(range(1, n + 1))
    return list(dict.fromkeys(result))



def explicit_replacement(state: dict, delta: Delta, text: str) -> tuple[str, str] | None:
    """Ground a missed topic switch in an explicit replacement request."""
    request = re.match(
        r"\s*(?:(?:算了(?:吧)?[\s，,。；;！!]+)?(?:不买|不看|不找)[^，,。；;]{1,24}了|算了(?:吧)?)[\s，,。；;！!]+"
        r"(?:(?:我)?(?:要|想)(?:看看?|找|买)|(?:帮我|给我|请)?(?:换成|换看|改看|改找|看看?|找|买))\s*(?P<goal>.+)",
        text,
    )
    old_type = norm(state.get("constraints", {}).get("category") or "")
    category = next((c for c in delta.changes if c.field == "category" and c.op == "set"), None)
    if not request or not old_type or not category or not isinstance(category.value, str):
        return None
    new_type = norm(category.value)
    overlapping_type = old_type in new_type or new_type in old_type
    if not new_type or category.source_text not in text:
        return None
    if overlapping_type and is_phone_case(old_type) == is_phone_case(new_type):
        return None
    goal = request["goal"]
    if reference_ordinals(text) or re.match(r"(?:这个|那个|这款|那款|上一款)", goal):
        return None

    def comparable(value: str) -> str:
        return norm(re.sub(r"[，,。.!！？?；;、]", "", _CAPACITY_PHRASE.sub("", value)))

    query = (delta.query or "").strip()
    source = comparable(goal)
    old_query = (state.get("query") or "").strip()
    # The failed retry can literally prefix the previous query to the new one.
    if old_query and query.startswith(old_query) and comparable(old_query) not in source:
        query = query[len(old_query):].strip(" ，,。；;")
    proposed = comparable(query)
    if proposed and proposed in source and old_type not in proposed:
        return query, goal
    return None



def _initial_constraints(state: dict, new_topic: bool, text: str) -> dict:
    previous = state.get("constraints", {})
    if not new_topic:
        return previous
    retained = {}
    for field, name in (("budget", "预算"), ("brand", "品牌")):
        pattern = rf"{name}\s*(?:仍然|还是)?(?:不变|照旧)|(?:沿用|保留)(?:原来的?|之前的)?\s*{name}"
        if field in previous and re.search(pattern, text):
            retained[field] = previous[field]
    return retained



def keep_capacity(query: str, text: str) -> str:
    capacities = list(_CAPACITY_PHRASE.finditer(text))
    if len(capacities) != 1 or re.search(r"不要|排除|不考虑|别买|不买", text):
        return query
    spec = capacities[0][0]
    query_specs = _CAPACITY_PHRASE.findall(query)
    if len(query_specs) == 1 and norm(query_specs[0]) == norm(spec):
        return query
    return f"{_CAPACITY_PHRASE.sub('', query).strip()} {spec}".strip()



_SHOPPING_INTRO = re.compile(
    r"^(?:有没有|(?:我)?(?:想要|想买|想找)|(?:请|麻烦)?(?:帮我|给我)?(?:推荐|找|买)(?:一下)?)"
    r"\s*(?:一(?:台|把|个|款|套|件|双|块)\s*)?"
)



def _keep_product_description(query: str, text: str) -> str:
    """Recover a literal modifier in a direct request such as “找磨砂的台灯”."""
    query = query.strip()
    if not re.fullmatch(r"[\u3400-\u9fff]{2,12}", query):
        return query
    phrases = set()
    for clause in re.split(r"[，,。；;！？!?\n]", text):
        clause = clause.strip()
        intro = _SHOPPING_INTRO.match(clause)
        if not intro:
            continue
        phrase = clause[intro.end():].strip().rstrip("呀啊呢吧吗").strip()
        detail, _, item = phrase.rpartition("的")
        if (item.strip() == query and 1 <= len(detail.strip()) <= 32
                and not re.search(r"预算|价格|价位|元|块钱|人民币|或者|还是|不要|不是|不想|不买|不找|这款|那款", detail)):
            phrases.add(phrase)
    return next(iter(phrases)) if len(phrases) == 1 else query



def _accessory_brand(value: dict) -> dict:
    brand = Brand.model_validate(value).model_dump()
    brand["include"] = [name for name in brand["include"] if norm(name) not in {"苹果", "apple", "iphone"}]
    return brand



_NEW_REQUEST = (r"(?:不要|不买|不想买|不想找|不考虑|排除|不接受|只要非)\s*二手(?:的)?"
                r"|二手(?:的)?\s*(?:不要|不买)|(?<!不)(?:只要|要|买|找|必须(?:是)?)\s*(?:原封|全新|未拆封)(?:的)?")



_USED_REQUEST = r"(?<!不)(?:只要|想买|想找|要找)\s*二手(?:的)?"



_CONDITION_RESET = r"(?:新旧|成色)\s*(?:不限|无所谓|都行|不限制)|取消.{0,4}(?:新旧|成色).{0,4}限制|二手(?:也)?(?:可以|行|能接受)"



_GAMING_REQUEST = r"(?:要|想要|得|希望|主要|平时)?\s*(?:适合|用来|拿来)?\s*打游戏(?:的)?"



_EXPLICIT_PHONE_BRAND = re.compile(r"(华为|荣耀|小米|苹果|三星|OPPO|vivo|一加)\s*(?=(?:智能)?手机)", re.I)



_BROAD_CATEGORIES = {"商品", "电子产品", "数码产品", "数码配件", "电脑配件", "电脑外设", "厨房电器",
                     "家用电器", "小家电", "厨房用品", "办公用品", "饮水器具", "箱包", "包", "伞", "雨伞", "雨具", "监控设备"}



_FILTER_RELEASE = {
    "budget": re.compile(r"(?:预算|价格|价位|价钱)(?:限制)?\s*(?:这(?:一)?条|这个)?\s*(?:不限制|不限|不用卡|随意|无所谓|都行|去掉|取消|撤销)|(?:取消|撤销|去掉)\s*(?:预算|价格限制)"),
    "brand": re.compile(r"品牌(?:限制)?\s*(?:这(?:一)?条|这个)?\s*(?:不限制|不限|随意|无所谓|都行|去掉|取消|撤销)|(?:取消|撤销|去掉)\s*品牌(?:限制)?"),
}



def ground_delta(state: dict, delta: Delta, user_text: str, *, recover_search_budget=False) -> tuple[Delta,list[str]]:
    """Resolve the shopping scope before validating changes to its conditions."""
    notes, changes = [], []
    explicit_reset=bool(re.search(r'重新开始|从头开始|清空.{0,5}(?:需求|条件)',user_text)) and not re.search(
        r'什么意思|是什么意思|怎么理解|你说的|你上轮|解释.{0,8}(?:重新开始|从头开始)',user_text)
    replacement = explicit_replacement(state, delta, user_text)
    query, scope = replacement or (delta.query, user_text)
    new_topic = delta.new_topic or explicit_reset or replacement is not None
    if explicit_reset and not query:
        restart_goal = re.search(
            r"(?:重新开始|从头开始|清空.{0,5}(?:需求|条件))[\s，,。]+(?:我)?(?:现在|这次)?"
            r"(?:想要|想|要)?(?:找|买|看)(?:一(?:个|款|件|把))?\s*([^，,。！？?]{2,80})", scope)
        if restart_goal:
            query = restart_goal[1].strip()
    case = apple_case_request(state, scope)
    if case and case.from_reply:
        new_topic = False
        query = state.get("query") or "苹果手机壳"
    elif case and state.get("query") and not is_phone_case(state["query"]):
        new_topic = True
    previous = _initial_constraints(state, new_topic, scope)
    if replacement:
        notes.append("按本轮明确换购的新商品清理旧需求")
    elif explicit_reset:
        notes.append("按用户明确的重新开始请求清空旧需求")
    if not re.search(r"如果|假如|假设|吗[？?]?$", scope.strip()):
        excludes_new = re.search(r"(?:不要|不买|不想买|不考虑)\s*(?:全新|原封|未拆封)|全新(?:的)?\s*不要", scope)
        new = None if excludes_new else re.search(_NEW_REQUEST, scope)
        used = re.search(_USED_REQUEST, scope)
        reset = re.search(_CONDITION_RESET, scope)
        explicit = new or used or reset
        condition = "new" if new else "used" if used else None
        if explicit and condition != previous.get("condition"):
            changes.append(Change(field="condition", op="set" if condition else "remove",
                                  value=condition, source_text=explicit[0]))
            notes.append("按原话更新商品新旧要求")
        if explicit and not new_topic and state.get("query") and explicit[0] == scope.strip(" 。！!，,"):
            query = state["query"]
    if (not new_topic and state.get("query") and re.fullmatch(_GAMING_REQUEST, scope.strip(" 。！!，,"))):
        query = state["query"] if "游戏" in state["query"] else f'{state["query"]} 游戏'
        notes.append("按原话保留商品与游戏用途")
    phone_brands = list(_EXPLICIT_PHONE_BRAND.finditer(scope))
    explicit_phone = (query and re.fullmatch(r"(?:华为|荣耀|小米|苹果|三星|oppo|vivo|一加)(?:智能)?手机", norm(query))
                      and len({norm(match[1]) for match in phone_brands}) == 1
                      and not re.search(r"不要|排除|不买|或者|对比|比较", scope))
    if explicit_phone:
        match = phone_brands[0]
        if not previous.get("brand") and not any(change.field == "brand" for change in delta.changes):
            changes.append(Change(field="brand", value={"include": [match[1]]}, source_text=match[0]))
            notes.append("按原话保存明确的手机品牌")
        if not previous.get("category") and not any(change.field == "category" for change in delta.changes):
            changes.append(Change(field="category", value="手机", source_text=scope))
    if query and not case and not delta.references and not reference_ordinals(user_text):
        described = _keep_product_description(query, scope)
        if described != query:
            notes.append("保留本轮原话中修饰商品的检索词")
            query = described
    clear_capacity = not new_topic and not _CAPACITY.search(scope) and re.search(
        r"容量.{0,5}(?:不限|不限制|无所谓|都行|去掉|取消)", scope)
    if clear_capacity:
        query = " ".join(_CAPACITY_PHRASE.sub(" ", query or state.get("query", "")).split())
    if query and not (delta.references or reference_ordinals(user_text)):
        volume_source = scope
        if not new_topic and not _CAPACITY.search(scope) and not clear_capacity:
            volume_source = state.get("query") or scope
        revised_query = keep_capacity(query, volume_source)
        if len(revised_query) > 300:
            raise ValueError("保留容量规格后的检索词不能超过300字符")
        if revised_query != query:
            notes.append("保留本轮明示的容量规格")
        query = revised_query

    if case:
        device = previous.get("compatibility") or {}
        model = case.model
        if not model and not case.universal and device.get("brand") == "苹果":
            model = device.get("model")
        if not query or not is_phone_case(query):
            query = scope.strip()
        query = case_query(query, model, case.universal)
        if len(query) > 300:
            raise ValueError("保留适配型号后的检索词不能超过300字符")
        category = previous.get("category") or "手机壳"
        if not is_phone_case(category):
            category = "手机壳"
        if previous.get("category") != category:
            changes.append(Change(field="category", value=category, source_text=case.source_text))
        compatibility = {"brand": "苹果", "model": model}
        if {key: value for key, value in compatibility.items() if value is not None} != device:
            changes.append(Change(field="compatibility", value=compatibility, source_text=case.source_text))
        notes.append("按原话保存手机壳的适配设备")
    elif query and is_phone_case(query) and (previous.get("compatibility") or {}).get("model"):
        query = case_query(query, previous["compatibility"]["model"])

    cancellation = r"不限|不限制|取消|撤销|去掉|不设|无所谓|不考虑|不要求|不要.*限制|不用.*限制"
    amounts = quoted_amounts(scope)
    price_scope = _committed_price_text(scope)
    budget_mentioned = bool(re.search(r"预算|价格|价钱|价位|元|块|人民币|硬上限", price_scope)
                            or (amounts and re.search(r"不超过|别超|以内|以下|至少|以上", price_scope)))
    previous_question = (state.get("history") or [{}])[-1].get("content","")
    model_reply = bool(case and case.from_reply and case.model)
    if not new_topic and not model_reply and amounts and re.search(r"预算|价位|多少钱",previous_question):
        budget_mentioned = True
    target = approximate_budget(scope)
    bounds = explicit_budget_bounds(scope)
    prior_budget = previous.get("budget") or {}
    replaces_ceiling = bool(not bounds and target is None and prior_budget.get("max_cents") is not None
                            and len(amounts) == 1 and re.search(r"预算\s*(?:改成|改到|调到|换成)", price_scope))
    if replaces_ceiling:
        bounds["max_cents"] = next(iter(amounts))
    budget_mentioned = budget_mentioned or bool(bounds)
    drop_ceiling = bool(re.search(r"不是硬上限|不设(?:最高价|上限)|没有上限|不限制上限|上限不硬卡|别当上限", scope))
    released = set()
    if not re.search(r"假如|如果|假设|但|只要|排除|不要", scope):
        for field, pattern in _FILTER_RELEASE.items():
            match = pattern.search(scope)
            if not match or field == "budget" and (bounds or target is not None):
                continue
            released.add(field)
            if field not in previous:
                continue
            changes.append(Change(field=field, op="remove", source_text=match[0]))
            notes.append("按原话撤销预算" if field == "budget" else "按原话撤销品牌")
            if field == "brand":
                old_brands = previous[field]
                candidate = query or state.get("query", "")
                for name in old_brands.get("include", []) + old_brands.get("exclude", []):
                    candidate = re.sub(re.escape(name), "", candidate, flags=re.I)
                query = candidate.strip() or state.get("query")
    skateboard = bool(query and (norm(query) == "滑板" or norm(query).endswith("的滑板"))
                      and "滑板" in scope and not re.search(r"手指滑板|指尖滑板|滑板车|活力板", scope))
    exact_types = [kind for kind in CATALOG_TYPES if query and kind in query and kind in scope]
    exact_type = exact_types[0] if len(exact_types) == 1 and not (delta.references or reference_ordinals(scope)) else None
    if exact_type and re.search(r"(?:不要|不买|排除)\s*" + re.escape(exact_type), scope):
        exact_type = None
    if exact_type and new_topic and not any(change.field == "category" for change in delta.changes):
        changes.append(Change(field="category", value=exact_type, source_text=exact_type))
    for change in delta.changes:
        if change.field == "condition" or change.field in released:
            continue
        if case and change.field in {"category", "compatibility"}:
            continue
        if (skateboard and change.field == "category" and change.op == "set"
                and change.value in ("运动器材", "体育用品", "运动用品")):
            change = change.model_copy(update={"value": "滑板"})
            notes.append("按原话将宽泛品类校准为滑板")
        if (exact_type and change.field == "category" and change.op == "set"
                and change.value != exact_type and isinstance(change.value, str)
                and (new_topic or change.value in _BROAD_CATEGORIES)):
            change = change.model_copy(update={"value": exact_type})
            notes.append("按原话将宽泛品类校准为明确商品类型")
        if (case and change.field == "brand" and change.op == "set" and isinstance(change.value, dict)
                and not apple_is_accessory_brand(scope)):
            brand = _accessory_brand(change.value)
            if not any(brand.values()):
                continue
            change = change.model_copy(update={"value": brand})
        if change.field == "compatibility" and change.op == "set":
            value = Compatibility.model_validate(change.value).model_dump(exclude_none=True)
            if not is_phone_case(query or state.get("query", "")) or any(norm(v) not in norm(scope) for v in value.values()):
                notes.append("忽略本轮原话无法确认的适配设备")
                continue
        if new_topic and change.field == "brand" and change.op == "set" and isinstance(change.value, dict):
            brand = Brand.model_validate(change.value).model_dump()
            named = {key: [name for name in names if norm(name) in norm(scope)] for key, names in brand.items()}
            if not any(named.values()):
                notes.append("忽略新目标没有重申的品牌")
                continue
            if named != brand:
                notes.append("从新目标的品牌条件中去掉未重申的旧品牌")
            change = change.model_copy(update={"value": named})
        old_value = previous.get(change.field)
        proposed=({**(old_value or {}),**change.value} if isinstance(change.value,dict)
                  and change.field in ('budget','brand','compatibility') else change.value)
        semantic_budget_change=change.field=='budget' and (target is not None or '不是硬上限' in scope)
        if ((change.op=='set' and proposed==old_value) or (change.op=='remove' and old_value is None)) and not semantic_budget_change:
            notes.append('忽略没有改变已有条件的重复字段：'+change.field)
            continue
        if change.field != "budget":
            changes.append(change); continue
        if not budget_mentioned or model_reply:
            notes.append("忽略模型对本轮未提及预算的修改")
            continue
        if change.op == "remove" and not re.search(cancellation,change.source_text):
            notes.append("忽略缺少明确撤销依据的预算remove")
            continue
        if (drop_ceiling and change.op == "set" and isinstance(change.value,dict)
                and change.value.get("target_cents") is not None):
            change = change.model_copy(update={"value":{**change.value,"max_cents":None}})
            notes.append("按用户明确声明取消硬上限，保留目标预算")
        if change.op=='set' and isinstance(change.value,dict) and target is not None:
            if not bounds and not re.search(r'最多|至少|不超过|不低于|以内|以下|以上',price_scope):
                value={**change.value,'target_cents':target}
                for field in ('min_cents','max_cents'):
                    if field in value and value[field] is not None:value.pop(field)
                if drop_ceiling:value['max_cents']=None
                change=change.model_copy(update={'value':value})
                notes.append('本轮约数预算仅作为目标，不增加硬上下限')
        changes.append(change)
    # A literal currency bound takes precedence over numbers describing a product.
    if bounds and bounds.get('min_cents', 0) <= bounds.get('max_cents', 10**18):
        if not re.search(r'假如|如果|假设|大概|左右|不是硬|不限制|取消|撤销|不考虑',price_scope):
            budget=next((c for c in changes if c.field=='budget' and c.op=='set' and isinstance(c.value,dict)),None)
            if budget:
                amount_fields = {key: value for key, value in budget.value.items() if key == 'target_cents'}
                changes=[c.model_copy(update={'value':{**amount_fields,**bounds}, 'source_text':scope if len(scope)<=500 else c.source_text})
                         if c is budget else c for c in changes]
                notes.append('以本轮明示金额为准校准预算边界')
    if ((recover_search_budget or replaces_ceiling) and bounds and not model_reply and (query or state.get("query"))
            and bounds.get("min_cents", 0) <= bounds.get("max_cents", 10**18)
            and not re.search(r"假如|如果|假设|大概|左右|不是硬|不限制|取消|撤销|不考虑", price_scope)
            and not any(change.field == "budget" for change in changes)
            and any((previous.get("budget") or {}).get(key) != value for key, value in bounds.items())):
        changes.append(Change(field="budget", value=bounds, source_text=scope))
        notes.append("按本轮明示金额补齐检索预算")
    references = [] if new_topic or model_reply else delta.references
    explicit=reference_ordinals(user_text)
    if explicit and state.get('shown') and all(1<=i<=len(state['shown']) for i in explicit):
        if references!=explicit:notes.append('按本轮明确商品序号对齐references')
        references=explicit
    if explicit_reset and query is None:
        query = ""
    return delta.model_copy(update={"changes": changes, "references": references,
                                    "new_topic": new_topic, "query": query}), notes



def requests_restart(text: str) -> bool:
    return bool(re.search(r"从头开始|重新开始|清空.*(?:需求|条件)", text))


def supports_condition(value: str, source: str, user_text: str) -> bool:
    rejects_used = re.search(_NEW_REQUEST, user_text)
    if value == "used":
        used = re.search(r"二手|翻新|旧机|[一二三四五六七八九0-9]+成新|[5-9][0-9]?新|used", source, re.I)
        return bool(used and not rejects_used and not re.search(_CONDITION_RESET, user_text))
    new = re.search(r"全新|新机|未拆|原封|未激活|一手|brand new", source, re.I)
    return bool(new or rejects_used)


def supports_removal(field: str, source: str) -> bool:
    release = _FILTER_RELEASE.get(field)
    return bool(re.search(r"不限|不限制|取消|撤销|去掉|不设|无所谓|不考虑|不要求|不要.*限制|不用.*限制", source)
                or field == "condition" and re.search(_CONDITION_RESET, source)
                or release and release.search(source))


def apply_delta(state: dict, delta: Delta, user_text: str) -> dict:
    """Only explicitly mentioned fields change; quoted spans are audited."""
    result = copy.deepcopy(state)
    result.pop("normalization_notes", None)
    fields = [x.field for x in delta.changes]
    if len(set(fields)) != len(fields):
        raise ValueError("同一轮不能重复更新同一字段")
    if any(c.source_text not in user_text for c in delta.changes):
        raise ValueError("字段变更缺少当前用户原文依据")
    if any(i < 1 or i > len(state.get("shown", [])) for i in delta.references):
        raise ValueError("指代编号不在上一轮展示列表")
    explicit = reference_ordinals(user_text)
    if state.get("shown") and any(m["count"] and _shown_prefix(user_text, m) for m in _REFERENCE.finditer(user_text)):
        if any(i < 1 or i > len(state["shown"]) for i in explicit):
            raise ValueError("指代编号不在上一轮展示列表")
        if delta.new_topic or (delta.references and delta.references != explicit):
            raise ValueError("上轮前几款须按原展示顺序引用："+str(explicit))
        delta = delta.model_copy(update={"references": explicit})
    if state.get("shown") and set(explicit) - set(delta.references):
        raise ValueError("本轮明确出现的商品序号不能遗漏："+str(explicit))
    if delta.new_topic and state.get("query"):
        category_change = next((c for c in delta.changes if c.field == "category" and c.op == "set"),None)
        old_type = state.get("constraints",{}).get("category") or ""
        explicit_switch = bool(old_type and delta.query and old_type not in delta.query and
            norm(delta.query) in norm(user_text) and re.search(r"(?:不买|不找|不看).{0,8}"+re.escape(old_type),user_text))
        if not (requests_restart(user_text) or explicit_switch) and (not category_change or category_change.value == old_type):
            raise ValueError(
                "new_topic=true 会清空已有条件。仍买同类商品时请设 new_topic=false，"
                "保留原有品牌和预算中未变的条件，只更新本轮改变的用途、筛选或工具。"
                "若确实改找另一类商品，请在 changes 中用本轮原话给出新的 category。"
            )
    constraints = {} if delta.new_topic else copy.deepcopy(state.get("constraints", {}))
    for change in delta.changes:
        if change.op == "set" and change.value is None:
            raise ValueError("设置需求时须提供具体值；撤销已有条件须使用 remove")
        if change.op == "set" and change.field == "compatibility":
            device = Compatibility.model_validate(change.value).model_dump(exclude_none=True)
            prior_device = constraints.get("compatibility") or {}
            source = norm(change.source_text)
            case = apple_case_request(state, user_text)
            for key,v in device.items():
                known_iphone = key == "model" and (v in mentioned_models(change.source_text) or case and v == case.model)
                apple = key == "brand" and v == "苹果" and (case or "iphone" in source or "apple" in source)
                if norm(v) not in source and prior_device.get(key) != v and not (known_iphone or apple):
                    raise ValueError("适配设备的品牌和型号须来自本轮原话或已有适配要求")
        if change.field == "condition" and change.op == "set":
            if not supports_condition(change.value, change.source_text, user_text):
                result["normalization_notes"] = ["用户原话未支持模型提出的新旧要求，保留原有条件。"]
                continue
        prior = constraints
        if delta.new_topic and change.field == "budget":
            prior = _initial_constraints(state, True, change.source_text)
        validate_budget_change(change, prior)
        if change.op == "remove":
            if change.value is not None:
                raise ValueError("撤销字段时 value 必须为 null")
            if not supports_removal(change.field, change.source_text):
                raise ValueError("撤销需要明确取消依据，‘不变’绝不表示撤销")
            constraints.pop(change.field, None)
        else:
            if change.field in ("budget","brand","compatibility") and isinstance(change.value,dict):
                constraints[change.field] = {**(constraints.get(change.field) or {}),**change.value}
            else:
                constraints[change.field] = change.value
    result["constraints"] = Constraints.model_validate(constraints).model_dump(exclude_none=True)
    if delta.query is not None:
        if not delta.new_topic and state.get("query"):
            colors = ("红色","绿色","蓝色","白色","黑色","灰色","粉色","黄色","紫色","米色","金色","银色")
            color_changed = any(c in user_text for c in colors) or bool(re.search(r"颜色.*(?:不限|随意|都行|不要求|无所谓)",user_text))
            if not color_changed and any(c in state["query"] and c not in delta.query for c in colors):
                raise ValueError("用户没有修改颜色，Query不能丢掉旧颜色要求")
            if "brand" not in fields:
                for brand in (constraints.get("brand") or {}).get("include",[]):
                    if norm(brand) in norm(state["query"]) and norm(brand) not in norm(delta.query):
                        raise ValueError("用户没有修改品牌，Query不能丢掉原品牌")
        result["query"] = delta.query.strip()
    elif delta.new_topic:
        raise ValueError("新话题必须给出新的搜索 Query")
    if "brand" in fields or delta.query is not None:
        previous_brands = ((state["constraints"].get("brand") or {}).get("include", [])
                           if "brand" in fields and not delta.new_topic else [])
        brand = constraints.get("brand") or {}
        retained = {norm(b) for b in brand.get("include", [])}
        device = (constraints.get("compatibility") or {}).get("brand")
        if device:
            retained.add(norm(device))
        for name in previous_brands + brand.get("exclude", []):
            if norm(name) in norm(result["query"]) and not any(norm(name) in b for b in retained):
                raise ValueError(f"查询词仍含原品牌{name}。按更新后的品牌重写 query，排除品牌只放在 brand.exclude。")
    result["references"] = [state["shown"][i - 1] for i in delta.references]
    if delta.new_topic:
        result["_model_memory"] = {"recent": [], "archived": 0, "earlier_requests": [], "preferences": []}
        result["evidence"] = {}
        result["shown"] = []
        result["references"] = []
        result.pop("_recall_pool", None)
        result.pop("catalog_source", None)
        result.pop("pending_clarification", None)
    result["revision"] = state.get("revision", 0) + 1
    return result

