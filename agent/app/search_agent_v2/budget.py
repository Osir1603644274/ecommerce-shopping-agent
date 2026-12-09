"""Literal currency parsing and budget validation."""
from __future__ import annotations
import re
import unicodedata
from .language import _NUMBER, _CAPACITY_PHRASE
from .contracts import Budget, Change
from .iphone_case import without_model_numbers


_ALPHANUMERIC_MODEL = re.compile(
    r"(?<![a-z0-9])(?!(?:rmb|cny|usd|budget)(?=[\s\d]))[a-z][a-z-]*[ \t-]*\d+(?:\.\d+)?[a-z0-9+]*"
    r"(?![a-z0-9.]|\s*(?:元|块|人民币|以内|以下|以上|左右|上下|封顶))", re.I)


def _price_text(text: str) -> str:
    text = without_model_numbers(_CAPACITY_PHRASE.sub(" ", unicodedata.normalize("NFKC", text)))
    text = _ALPHANUMERIC_MODEL.sub(" ", text)
    return re.sub(rf"(?:第\s*)?{_NUMBER}\s*(?:款|部|台|件|把)", " ", text)



def _committed_price_text(text: str) -> str:
    return re.split(r"[，,。；;！？?]\s*(?:如果|假如|假设|若|要是)", _price_text(text), maxsplit=1)[0]



def quoted_amounts(text: str) -> set[int]:
    text = _price_text(text)
    amounts = set()
    digits = {ch: i for i, ch in enumerate("零一二三四五六七八九")}
    digits.update({"两": 2, "〇": 0})
    for token in re.findall(_NUMBER, text):
        if token[0].isdigit():
            unit = {"万":10000,"千":1000,"百":100}.get(token[-1],1)
            value = float(token[:-1] if unit != 1 else token)*unit
        else:
            value, current = 0, 0
            for ch in token:
                if ch in digits:
                    current = digits[ch]
                else:
                    unit = {"十":10,"百":100,"千":1000,"万":10000}[ch]
                    if unit == 10000:
                        value = (value+current)*unit; current = 0
                    else:
                        value += (current or 1)*unit; current = 0
            # Colloquial endings such as 二百五 and 一千二 omit the next unit.
            scale = {"百": 10, "千": 100, "万": 1000}.get(token[-2], 1) if len(token) > 1 else 1
            value += current * scale
        amounts.add(round(value*100))
    return amounts



def explicit_budget_bounds(text: str) -> dict:
    """Literal currency bounds only; other language stays with the planner."""
    number = _NUMBER
    text = _committed_price_text(text)
    money=r'(?:元|块钱?)'
    found=[]
    patterns=[
        ('max_cents',rf'(?P<n>{number})\s*{money}\s*(?:以下|以内|内|封顶)'),
        ('max_cents',rf'(?:不要超过|不能超过|不能高于|不超过|别超过|别超|不超|不高于|最多|至多|最高)\s*(?P<n>{number})\s*{money}'),
        ('max_cents',rf'(?:预算\s*(?:最高|最多|不超过|压到)|(?:预算\s*)?上限\s*(?:改到|改成|降到|提高到|调到|是|为)?)\s*(?P<n>{number})\s*(?:{money})?(?=$|[\s，,。！？!？])'),
        ('min_cents',rf'(?P<n>{number})\s*{money}\s*(?:以上|起)'),
        ('min_cents',rf'(?:至少|不能低于|不低于|必须超过|必须高于|最低|起码)\s*(?P<n>{number})\s*{money}')]
    for field,pattern in patterns:
        for match in re.finditer(pattern,text):
            if re.search(r'不是|不要|不考虑',text[max(0,match.start()-4):match.start()]):continue
            amounts=quoted_amounts(match['n'])
            if len(amounts)==1:found.append((match.end(),field,next(iter(amounts))))
    ranges=list(re.finditer(rf'(?P<lo>{number})\s*(?:{money})?\s*(?:到|至|[-~～])\s*(?P<hi>{number})\s*{money}',text))
    for match in ranges:
        if re.search(r'不是|不要|不考虑',text[max(0,match.start()-4):match.start()]):continue
        for field,part in [('min_cents','lo'),('max_cents','hi')]:
            amounts=quoted_amounts(match[part])
            if len(amounts)==1:found.append((match.end(),field,next(iter(amounts))))
    result={field:value for _,field,value in sorted(found)}
    return result



def approximate_budget(text: str) -> int | None:
    number = _NUMBER
    text = _price_text(text)
    values=set()
    for pattern in [rf'(?:大概|大约|差不多|大致|预算约|(?<!预)约)\s*(?P<n>{number})',
                    rf'预算\s*(?:是|为)?\s*(?P<n>{number})\s*(?:元|块钱?)?(?=$|[，,。！？!?；;])',
                    rf'(?P<n>{number})\s*(?:元|块钱?)?\s*(?:左右|上下)',
                    rf'(?P<n>{number})\s*(?:元|块钱?)?\s*(?:只是|仅是|只当作?)\s*(?:预算)?目标']:
        for match in re.finditer(pattern,text):values.update(quoted_amounts(match['n']))
    return next(iter(values)) if len(values)==1 else None



def validate_budget_change(change: Change, previous: dict):
    if change.field != "budget" or change.op != "set":
        return
    value = Budget.model_validate(change.value).model_dump(exclude_none=True)
    old = previous.get("budget") or {}
    amounts = quoted_amounts(change.source_text)
    source = _price_text(change.source_text)
    for key, number in value.items():
        if number == old.get(key):
            continue
        if key == "min_cents" and number == 0 and not re.search(r"至少|以上|不低于|下限|到|至|[-~～]",source):
            # Zero is the domain floor of a non-negative price, not an inferred
            # positive lower limit. A stated range still must preserve its lower bound.
            continue
        if number not in amounts:
            raise ValueError(f"预算字段{key}={number}不在原文明示金额（分）{sorted(amounts)}中；元转分应乘100")
        revises_ceiling = old.get("max_cents") is not None and re.search(r"预算\s*(?:改成|改到|调到|换成)", source)
        if key == "max_cents" and not revises_ceiling and not re.search(r"以下|以内|(?:元|块钱?)\s*内|封顶|最多|至多|最高|不要超过|不能超过|不能高于|不超过|别超过|别超|不超|不高于|上限|到|至|[-~～]",source):
            raise ValueError("未明确上限，不能把预算目标变成硬上限")
        if key == "min_cents" and not re.search(r"以上|至少|不能低于|不低于|必须超过|必须高于|起|下限|到|至|[-~～]",source):
            raise ValueError("未明确下限，不能推测预算下限")

