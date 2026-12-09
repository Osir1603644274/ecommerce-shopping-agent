"""Catalog identity and product evidence matching."""
from __future__ import annotations
import re
import unicodedata
from .language import norm, _NUMBER, _CAPACITY_PHRASE
from .budget import quoted_amounts
from .iphone_case import mentioned_models


CATALOG_TYPES = {
    "折叠伞": (("雨伞及防雨用品", "儿童雨伞/防晒伞"), r"折叠|[二三四五六2-6]折"),
    "保温杯": (("快速制冷杯/保温杯", "保温容器", "饮水器具"), r"保温.{0,8}杯|杯.{0,8}保温"),
    "耳机": (("耳机/麦克风",), r"耳机|headphones?"),
    "电热水壶": (("电热水壶",), None),
    "电饭煲": (("电饭煲设备",), None),
    "背包": (("功能箱包双肩包", "女士包袋"), r"背包|双肩包"),
    "监控摄像头": (("智能监控摄像头", "监控设备", "监控摄像设备"), r"摄像头|监控摄像机"),
    "键盘": (("键盘/鼠标",), r"键盘|keyboard"),
    "鼠标": (("键盘/鼠标",), r"鼠标|mouse"),
    "显示器": (("显示器及配件",), r"显示器|显示屏|monitor"),
}



def _volumes_ml(text: str) -> set[int]:
    values = set()
    text = unicodedata.normalize("NFKC", text).casefold()
    for amounts, unit in re.findall(rf"((?:{_NUMBER}\s*[/、]\s*)*{_NUMBER})\s*(毫升|升(?!级)|ml|l)(?=$|[^a-z]|x\s*\d)", text):
        for amount in re.findall(_NUMBER, amounts):
            if re.fullmatch(r"\d+(?:\.\d+)?", amount):
                value = float(amount)
            else:
                value = next(iter(quoted_amounts(amount)), 0) / 100
            values.add(round(value * (1000 if unit in {"升", "l"} else 1)))
    return values



def filter_product(product: dict, constraints: dict, resolved: dict, *, query: str = "") -> tuple[str, list[str]]:
    """Resolved brand/category IDs come from catalog dictionaries, never LLM IDs."""
    unknown, conflicts = [], []
    budget = constraints.get("budget") or {}
    price = product.get("price_cents")
    if budget.get("min_cents") is not None or budget.get("max_cents") is not None:
        if price is None:
            unknown.append("价格未知")
        else:
            if budget.get("min_cents") is not None and price < budget["min_cents"]:
                conflicts.append("低于预算下限")
            if budget.get("max_cents") is not None and price > budget["max_cents"]:
                conflicts.append("超过预算上限")
    brand = constraints.get("brand") or {}
    bid = str(product.get("brand_id", ""))
    known_brand = product.get("brand_known", False)
    for mode in ("include", "exclude"):
        if not brand.get(mode):
            continue
        mapping = resolved.get("brand", {}).get(mode, {})
        ids = set(mapping.get("ids", []))
        unresolved = mapping.get("unresolved", [])
        if not known_brand:
            unknown.append("品牌未知")
        elif mode == "include" and bid not in ids:
            (unknown if unresolved else conflicts).append("要求品牌未确认" if unresolved else "品牌不符")
        elif mode == "exclude" and bid in ids:
            conflicts.append("命中排除品牌")
        elif unresolved:
            unknown.append("排除品牌未确认")
    if ("华为" in (brand.get("include") or []) and bid == "145"
            and re.search(r"(?<!王者)荣耀(?:x\d|play\d|magic\d|畅玩\d|[1-9]\d)|华为x40(?!\d)", norm(product.get("title") or ""))):
        unknown.append("商品标题与目录品牌存在冲突")
    if constraints.get("category"):
        allowed = resolved.get("category", [])
        values = {str(x) for x in product.get("category_ids", []) if not str(x).endswith(":0")}
        if not allowed:
            unknown.append("需求品类未映射")
        elif not values.intersection(allowed):
            # A missing leaf cannot establish a conflict with a requested leaf.
            if str((product.get("category_ids") or ["3:0"])[-1]).endswith(":0"):
                unknown.append("商品细分类未知")
            else:
                conflicts.append("品类不符")
        _, title_pattern = CATALOG_TYPES.get(constraints["category"], ((), None))
        if title_pattern and not re.search(title_pattern, product.get("title") or "", re.I):
            unknown.append("商品标题未确认具体类型")
    condition = constraints.get("condition")
    if condition:
        title = norm(product.get("title") or "")
        categories = product.get("categories") or []
        used = any(name.startswith("二手") for name in categories) or bool(re.search(
            r"(?<!非)二手|[5-9五六七八九]成新|(?:9[0-9]|[5-9])新(?!款)|官换|翻新|拆机", title))
        new = bool(re.search(r"(?<!非)全新(?:未拆|正品|手机|机|现货|国行|未激活|$)|未拆封|原封未拆", title))
        # Source titles also express new stock as two separate claims, e.g.
        # "原封正品 未激活". Neither "新品/新款" nor an ordinary phone category
        # establishes condition. Used/refurbished evidence still takes priority.
        sealed_inactive = (re.search(r"(?<![非不])原封", title)
                           and re.search(r"(?<![非不])未激活", title)
                           and not re.search(r"非原封|不是原封|非未激活|不是未激活|已激活", title))
        new = new or bool(sealed_inactive)
        observed = "used" if used else "new" if new else None
        if observed is None:
            unknown.append("商品新旧未确认")
        elif observed != condition:
            conflicts.append("商品新旧不符")
    compatibility = constraints.get("compatibility") or {}
    model = compatibility.get("model")
    if compatibility.get("brand") == "苹果" and model and model not in mentioned_models(product.get("title") or ""):
        unknown.append("标题未确认适配型号")
    capacity = _CAPACITY_PHRASE.findall(query)
    if len(capacity) == 1 and not re.search(r"大概|大约|约|左右|上下|不要|排除", query):
        expected, offered = _volumes_ml(query), _volumes_ml(product.get("title") or "")
        if len(expected) == 1:
            target = next(iter(expected))
            if len(offered) != 1:
                unknown.append("标题未确认单件容量")
            else:
                amount = next(iter(offered))
                at_most = re.search(r"不超过|最多|以内|以下", capacity[0])
                at_least = re.search(r"不低于|至少|以上", capacity[0])
                matches = amount <= target if at_most else amount >= target if at_least else amount == target
                if not matches:
                    conflicts.append("商品标注容量不符")
    if "纯净水" in query and not re.search(r"(?:不要|排除|不买)\s*纯净水", query):
        if "纯净水" not in (product.get("title") or ""):
            unknown.append("标题未确认是纯净水")
    if "无糖可乐" in norm(query) and not re.search(r"(?:不要|排除|不买)\s*无糖", query):
        title = norm(product.get("title") or "")
        if not re.search(r"无糖|0糖|零糖|零度", title) or re.search(r"随机|混装|可选|雪碧|芬达|原味[/、和及]|(?<!不)(?:有糖|含糖)", title):
            unknown.append("标题未确认全部为无糖可乐")
    return ("conflict", conflicts) if conflicts else (("unknown", list(dict.fromkeys(unknown))) if unknown else ("match", []))
