"""Validated model output and requirement data contracts."""
from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .language import norm
from .skills import REGISTRY


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")



class Budget(Strict):
    min_cents: int | None = Field(default=None, ge=0)
    max_cents: int | None = Field(default=None, ge=0)
    target_cents: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.min_cents is not None and self.max_cents is not None and self.min_cents > self.max_cents:
            raise ValueError("预算下限不能超过上限")
        if self.target_cents is not None:
            if self.min_cents is not None and self.target_cents < self.min_cents:
                raise ValueError("预算目标低于旧下限；若用户已改变预算，请显式将旧min_cents设为null")
            if self.max_cents is not None and self.target_cents > self.max_cents:
                raise ValueError("预算目标超过旧上限；若用户已改为大概预算，请显式将旧max_cents设为null")
        return self



class Brand(Strict):
    include: list[str] = Field(default_factory=list, max_length=10)
    exclude: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def disjoint(self):
        if {norm(x) for x in self.include} & {norm(x) for x in self.exclude}:
            raise ValueError("同一品牌不能同时要求和排除")
        return self



class Compatibility(Strict):
    brand: str | None = Field(default=None, min_length=1, max_length=80)
    model: str | None = Field(default=None, min_length=1, max_length=80)



class Constraints(Strict):
    budget: Budget | None = None
    brand: Brand | None = None
    category: str | None = Field(default=None, max_length=80)
    compatibility: Compatibility | None = None
    condition: Literal["new", "used"] | None = None



class Change(Strict):
    field: Literal["budget", "brand", "category", "compatibility", "condition"]
    op: Literal["set", "remove"] = "set"
    value: Any = None
    source_text: str = Field(min_length=1, max_length=500)



class Delta(Strict):
    query: str | None = Field(default=None, max_length=300)
    new_topic: bool = False
    changes: list[Change] = Field(default_factory=list, max_length=5)
    references: list[int] = Field(default_factory=list, max_length=10)



class Decision(Strict):
    action: Literal["answer", "clarify", "search", "read_products"]
    tool: Literal["local.search", "local.read_products", "jd.search_phones", "jd.get_phone"] | None = None
    reason: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=1500)
    search_query: str | None = Field(default=None, max_length=300)
    title_keyword: str | None = Field(default=None, max_length=300)
    load_skill: str | None = Field(default=None, exclude_if=lambda name: name is None)
    product_ids: list[str] = Field(default_factory=list, max_length=10)
    citations: list[dict[str, str | int]] = Field(default_factory=list, max_length=20)
    read_context: Literal["product", "requirements", "task"] | None = None
    focus_quote: str = Field(default="", max_length=180)

    @model_validator(mode="after")
    def validate_selected_tool(self):
        if self.load_skill is not None and (
                self.load_skill not in REGISTRY or self.tool not in ("jd.search_phones", "jd.get_phone")):
            raise ValueError("load_skill 只可随京东手机搜索或读取动作指定已注册的技能名称")
        if self.title_keyword is not None and (self.tool != "jd.search_phones" or self.search_query is not None):
            raise ValueError("title_keyword 只用于京东手机标题检索，请只给出一组检索参数")
        options = {"search": ("local.search", "jd.search_phones"),
                   "read_products": ("local.read_products", "jd.get_phone")}
        if self.action in options and self.tool not in options[self.action]:
            raise ValueError(f"{self.action} 需要选择一个工具：{', '.join(options[self.action])}")
        if self.action not in options and self.tool is not None:
            raise ValueError("回答或追问应省略 tool")
        return self

