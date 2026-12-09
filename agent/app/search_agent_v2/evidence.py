"""Citation validation and explicitly non-transactional demo prices."""
from __future__ import annotations
import hashlib
from .contracts import Decision


def budget_match(price_cents, budget):
    low, high = (budget or {}).get("min_cents"), (budget or {}).get("max_cents")
    if low is None and high is None:
        return None
    if price_cents is None:
        return "unknown"
    if (low is not None and price_cents < low) or (high is not None and price_cents > high):
        return "outside_range"
    return "within_range"


def validate_citations(decision: Decision, evidence: dict) -> None:
    for citation in decision.citations:
        product = evidence.get(citation.get("id"))
        field = citation.get("field", "title")
        if product is None or not isinstance(field, str):
            raise ValueError("引用的商品或字段未知")
        if field != "title":
            value = citation.get("value")
            if field.startswith("specs."):
                expected = (product.get("specs") or {}).get(field[6:])
            else:
                expected_field = ("sampled_price_cents" if product.get("price_source") == "jd_phone_dataset"
                                  else "demo_price_cents")
                if field != expected_field or type(value) is not int:
                    raise ValueError("引用须使用该商品实际价格来源和整数分")
                expected = product.get("price_cents")
            if value in (None, "") or expected != value:
                raise ValueError("引用值与该商品返回的字段不符：" + field)
            continue
        quote = citation.get("quote", "")
        if not isinstance(quote, str):
            raise ValueError("标题引用应为连续原文")
        if product is not None and quote and quote not in product["title"]:
            # Formatting-only recovery: models sometimes remove title spaces.
            # Match exactly the same non-whitespace characters, then restore
            # the original span; never fuzzy-match attributes or another ID.
            positions=[i for i,ch in enumerate(product["title"]) if not ch.isspace()]
            compact="".join(product["title"][i] for i in positions)
            requested="".join(ch for ch in quote if not ch.isspace())
            start=compact.find(requested) if requested else -1
            if start>=0:
                quote=product["title"][positions[start]:positions[start+len(requested)-1]+1]
                citation["quote"]=quote
        if product is None or not quote or quote not in product["title"]:
            raise ValueError("商品引用必须来自该商品的原始标题")
    if any(pid not in evidence for pid in decision.product_ids):
        raise ValueError("不能引用尚未获得的商品")



def simulated_price(item_id: str, title: str, categories: list[str]) -> int:
    """Stable DEMO values; NEVER a claim of observed price or a commerce quote."""
    text = title + " " + " ".join(categories)
    if any(x in text for x in ("手机壳", "保护壳", "保护膜", "数据线")):
        low, high = 9, 99
    elif any(x in text for x in ("手机设备", "二手手机", "智能手机")):
        low, high = 300, 6000
    elif any(x in text for x in ("洗发", "水杯", "拖把", "拖布")):
        low, high = 10, 180
    else:
        low, high = 20, 800
    h = int(hashlib.sha256(("demo-price-v1:" + item_id).encode()).hexdigest()[:12], 16)
    return (low + h % (high-low+1)) * 100

