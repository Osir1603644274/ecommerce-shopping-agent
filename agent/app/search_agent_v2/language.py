"""Shared text normalization and numeric token patterns."""
from __future__ import annotations
import re
import unicodedata


def norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())



_NUMBER = r"(?:\d+(?:[.．]\d+)?[万千百]?|[零〇一二两三四五六七八九十百千万]+)"



_CAPACITY = re.compile(rf"{_NUMBER}\s*(?:毫升|升(?!级)|(?:[mｍ][lｌ]|[lｌ]|㎖|ℓ)(?![a-z]))", re.I)



_CAPACITY_PHRASE = re.compile(
    rf"(?:(?:不超过|不低于|最多|至少|大概|大约|约)\s*)?{_CAPACITY.pattern}"
    r"(?:\s*(?:以内|以下|以上|左右|上下))?",
    re.I,
)

