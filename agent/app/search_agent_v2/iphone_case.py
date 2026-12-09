"""Ground iPhone case compatibility in the user's actual device wording."""
from dataclasses import dataclass
import re
import unicodedata


_APPLE = re.compile(r"苹果|(?<![a-z])iphone(?![a-z])", re.I)
_CASE = re.compile(r"手机(?:保护)?[壳套]|手机.{0,6}(?:配|买|换|用).{0,6}[壳套](?!装)")
_SUFFIX_NAMES = r"Pro\s*Max|Pro|Plus|Mini|Air|[esc]"
_CHINESE_DIGITS = "零一二三四五六七八九"
_CHINESE_ONES = _CHINESE_DIGITS[1:]
# Require a model boundary so phrases like 苹果三防 and 苹果十二生肖 stay intact.
_CHINESE_FAMILY = (
    rf"(?:[{_CHINESE_ONES[1:]}]?十[{_CHINESE_ONES}]?|[{_CHINESE_ONES}])"
    rf"(?=$|[\s的壳套，。！？、,.!?/＋+（）()]|手机|保护[壳套]|基础版|标准版|普通款|{_SUFFIX_NAMES})"
)
_FAMILY = rf"(?P<family>\d{{1,2}}|SE|XS|XR|X|{_CHINESE_FAMILY})"
_SUFFIX = rf"(?P<suffix>{_SUFFIX_NAMES})"
_MODEL = rf"{_FAMILY}(?:\s*{_SUFFIX})?(?![a-z0-9]|\s*(?:元|块|人民币))"
_NAMED_MODEL = re.compile(rf"(?:iphone|苹果)\s*{_MODEL}", re.I)
_SUFFIXED_MODEL = re.compile(rf"(?<![a-z0-9]){_FAMILY}\s*{_SUFFIX}(?![a-z0-9])", re.I)
_MODEL_REPLY = re.compile(
    rf"\s*(?:我的(?:手机|型号)?是|用的是|型号是|是)?\s*(?P<device>(?:iphone|苹果)?\s*{_MODEL})"
    rf"\s*(?:的|[，,、\s]*(?:基础版|标准版|普通款|普通版|那一?款|那一?台))?[。！!\s]*",
    re.I,
)


@dataclass(frozen=True)
class CaseRequest:
    model: str | None
    source_text: str
    from_reply: bool = False
    universal: bool = False


def is_phone_case(text: str) -> bool:
    if _CASE.search(text):
        return True
    return bool(_APPLE.search(text) and re.search(r"保护[壳套]", text)
                and not re.search(r"ipad|平板|macbook|电脑|airpods|耳机|watch|手表", text, re.I))


def apple_is_accessory_brand(text: str) -> bool:
    return bool(re.search(r"苹果(?:官方|原装|手机壳原装)|(?:原装|(?:指定)?品牌|牌子)\s*(?:是|要|的)?\s*苹果", text))


def allows_universal(text: str) -> bool:
    return bool(re.search(r"不限型号|型号(?:先)?不限|不(?:用|必|再)?(?:限定|指定|限制)型号|先(?:看看?|浏览|搜搜?).{0,8}通用", text))


def _display_model(match: re.Match) -> str:
    family = unicodedata.normalize("NFKC", match["family"]).upper()
    if family in _CHINESE_DIGITS:
        family = str(_CHINESE_DIGITS.index(family))
    elif "十" in family:
        tens, ones = family.split("十")
        family = str(10 * _CHINESE_DIGITS.index(tens or "一") + _CHINESE_DIGITS.index(ones or "零"))
    suffix = re.sub(r"\s+", "", (match["suffix"] or "").lower())
    variants = {"promax": " Pro Max", "pro": " Pro", "plus": " Plus", "mini": " mini", "air": " Air"}
    return f"iPhone {family}{variants.get(suffix, suffix)}"


def _model_mentions(text: str):
    # A short variant inside an explicitly named model is the same mention.
    for pattern in (_NAMED_MODEL, _SUFFIXED_MODEL):
        for match in pattern.finditer(text):
            if not re.search(r"不要|不是|不适用|不支持|排除", text[max(0, match.start() - 8):match.start()]):
                yield match


def mentioned_models(text: str) -> set[str]:
    return {_display_model(match) for match in _model_mentions(text)}


def without_model_numbers(text: str) -> str:
    return _SUFFIXED_MODEL.sub(" ", _NAMED_MODEL.sub(" ", text))


def apple_case_request(state: dict, text: str) -> CaseRequest | None:
    if re.search(r"第(?:\d+|[一二三四五六七八九十]+)(?:个|款|件|台)|这款|那款|上一款", text):
        return None
    if re.search(r"什么是|是什么|是什么意思|有什么区别|苹果(?:图案|造型|花纹|印花)", text):
        return None
    apple = _APPLE.search(text)
    if apple and is_phone_case(text) and not re.search(r"(?:不要|不看|不买)(?:苹果)?手机壳", text):
        matches = {_display_model(match): match[0] for match in _model_mentions(text)}
        if len(matches) == 1:
            model, source = next(iter(matches.items()))
            return CaseRequest(model, source)
        return CaseRequest(None, apple[0], universal=allows_universal(text))

    constraints = state.get("constraints", {})
    previous = state.get("query") or ""
    device = constraints.get("compatibility") or {}
    if not (is_phone_case(constraints.get("category") or "") or is_phone_case(previous)):
        return None
    if device.get("brand") != "苹果" and not _APPLE.search(previous):
        return None
    reply = _MODEL_REPLY.fullmatch(text)
    if reply:
        return CaseRequest(_display_model(reply), reply["device"].strip(), from_reply=True)
    if allows_universal(text) and not re.search(r"手机本体|找手机|买手机|推荐手机(?!壳)", text):
        return CaseRequest(None, text[:500], from_reply=True, universal=True)
    return None


def case_query(query: str, model: str | None, universal: bool = False) -> str:
    if model is None and not universal:
        return query
    query = " ".join(without_model_numbers(query).split())
    if not is_phone_case(query):
        query = (query.strip(" ，,。！？!?") + " 手机壳").strip()
    if model:
        if not apple_is_accessory_brand(query):
            query = re.sub(r"(?:苹果|iphone)\s*(?=手机(?:保护)?[壳套])", "", query, flags=re.I)
        return " ".join((model, query)).strip()
    return query if _APPLE.search(query) else f"苹果 {query}".strip()
