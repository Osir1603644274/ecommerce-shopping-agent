"""Deterministic reciprocal rank fusion and final score blending."""
from __future__ import annotations
import math


def fuse(routes: list[list[str]], limit: int = 300, reserve: int = 10) -> tuple[list[str], list[str]]:
    scores: dict[str, float] = {}
    for route in routes:
        for rank, item in enumerate(dict.fromkeys(route), 1):
            scores[item] = scores.get(item, 0) + 1 / (60 + rank)
    selected = sorted(scores, key=lambda item: (-scores[item], item))[:limit]
    added = []
    for route in routes:
        for item in route[:reserve]:
            if item not in selected:
                selected.append(item)
                added.append(item)
    return selected, added



def minmax(values: list[float]) -> list[float]:
    if not all(math.isfinite(v) for v in values):
        raise ValueError("排序分数存在非有限值")
    if not values:
        return []
    low, high = min(values), max(values)
    return [(v-low)/(high-low) for v in values] if high > low else [0.5] * len(values)



def final_rank(products: list[dict], ce: list[float], din: list[float] | None) -> list[dict]:
    if len(products) != len(ce) or (din is not None and len(products) != len(din)):
        raise ValueError("候选与分数数量不一致")
    cs, ds = minmax(ce), minmax(din) if din is not None else None
    result = []
    for i, product in enumerate(products):
        result.append({**product, "ce_score": ce[i], "din_score": din[i] if din is not None else None,
                       "score": .7*cs[i]+.3*ds[i] if ds is not None else cs[i]})
    # Unknown evidence must not displace confirmed matches simply through DIN.
    return sorted(result, key=lambda p: (p["match_status"] != "match", -p["score"], p["id"]))

