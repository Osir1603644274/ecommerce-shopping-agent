"""Generation shapes share the validation contract; semantic checks still run."""
import re
from .core import Budget, Brand, Compatibility, Delta, explicit_budget_bounds, quoted_amounts
from .iphone_case import is_phone_case
from . import jd_phones
from .requirements import requests_restart, supports_condition, supports_removal
from .skills import REGISTRY, phone_evidence


def output_schema(stage,payload=None):
    payload = payload or {}
    definitions={}
    def collect(model):
        schema=model.model_json_schema()
        definitions.update(schema.pop('$defs',{}))
        return schema
    def obj(properties, required):
        return {"type":"object","additionalProperties":False,"properties":properties,"required":required}
    if stage == "phone_compare":
        eligible = phone_evidence(payload)
        picks = [obj({"id": {"const": pid}, "evidence_ids": {
            "type": "array", "minItems": 1, "maxItems": min(3, len(ids)),
            "uniqueItems": True, "items": {"enum": ids}}}, ["id", "evidence_ids"])
            for pid, ids in eligible.items()]
        insufficient = obj({"comparison": {"const": "insufficient"}, "picks": {"const": []}},
                           ["comparison", "picks"])
        if not picks:
            return insufficient
        chosen = {"type": "array", "minItems": 1, "maxItems": min(3, len(picks)),
                  "items": {"oneOf": picks}, "uniqueItems": True}
        return {"oneOf": [obj({"comparison": {"const": "recommend"}, "picks": chosen},
                             ["comparison", "picks"]), insufficient]}
    string = {"type":"string"}
    citations = {"type":"array","maxItems":0,"items":obj({"id":string,"quote":string}, ["id","quote"])}
    alternatives = []
    for sku, card in (payload.get("evidence") or {}).items():
        pid = {"const":sku}
        alternatives.append(obj({"id":pid,"quote":string}, ["id","quote"]))
        fields = {"specs."+key: value for key,value in (card.get("specs") or {}).items() if value}
        for key in ("sampled_price_cents", "demo_price_cents"):
            if card.get(key) is not None:
                fields[key] = card[key]
        for field,value in fields.items():
            alternatives.append(obj({"id":pid,"field":{"const":field},"value":{"const":value}},
                                    ["id","field","value"]))
    if alternatives:
        citations = {"type":"array","maxItems":min(6,3*len(payload["evidence"])),"items":{"oneOf":alternatives}}
    answer = obj({"action":{"const":"answer"},"text":{"type":"string","maxLength":1500},"citations":citations},["action","text"])
    if stage == "evaluate" and payload.get("read_context") in ("product", "requirements"):
        answer["required"].append("citations")
        return answer
    delta = collect(Delta)
    budget, brand, compatibility = collect(Budget), collect(Brand), collect(Compatibility)
    for key, amount in explicit_budget_bounds(payload.get("user", "")).items():
        budget["properties"][key] = {"enum":[amount,None]}
    choices = [answer]
    choices.append(obj({"action":{"const":"clarify"},"text":string},["action","text"]))
    state = payload.get("state") or {}
    user = payload.get("user", "")
    remaining = payload.get("remaining_tools", 4)
    jd_search = None
    if remaining and payload.get("remaining_searches",1):
        tools = ["local.search"]
        if stage == "evaluate":
            tools = ["jd.search_phones"] if state.get("catalog_source") == jd_phones.SOURCE else tools
        elif "user" not in payload or jd_phones.available_for_search(state, user):
            tools.append("jd.search_phones")
        for tool in tools:
            search = obj({"action":{"const":"search"}, "tool":{"const":tool}, "search_query":string},
                         ["action","tool"])
            if tool == "jd.search_phones":
                search = obj({"action":{"const":"search"}, "tool":{"const":tool}, "title_keyword":string},
                             ["action","tool","title_keyword"])
                jd_search = search
            choices.append(search)
    ids = list(payload.get("evidence") or {}) if stage == "evaluate" else list(state.get("shown") or [])
    for tool in ("local.read_products","jd.get_phone"):
        allowed = [sku for sku in ids if sku.startswith("jd:") == (tool == "jd.get_phone")
                   and sku not in payload.get("already_read_ids",[])]
        if not allowed or remaining < 1:
            continue
        limit = min(len(allowed), remaining if tool == "jd.get_phone" else 10)
        if payload.get("requested_count"):
            limit = min(limit, payload["requested_count"])
        choices.append(obj({"action":{"const":"read_products"},"tool":{"const":tool},
            "product_ids":{"type":"array","minItems":1,"maxItems":limit,"items":{"enum":allowed}},
            "read_context":{"enum":["product","requirements","task"]},"focus_quote":string},
            ["action","tool","product_ids","read_context"]))
    if stage in ("plan", "update_plan") and REGISTRY and not payload.get("loaded_skill"):
        from .skills import simple_availability, needs_test_evidence
        for choice in choices:
            if not simple_availability(user) and choice["properties"].get("tool", {}).get("const") in ("jd.search_phones", "jd.get_phone"):
                choice["properties"]["load_skill"] = {"enum": list(REGISTRY)}
                if needs_test_evidence(user) and "product_ids" in choice["properties"]:
                    choice["required"].append("load_skill")
                    items = choice["properties"]["product_ids"]
                    items["maxItems"] = min(items["maxItems"], 3)
    decision = {"oneOf":choices}
    if isinstance(payload.get("state"), dict) and not payload["state"].get("shown"):
        delta["properties"]["references"]["maxItems"] = 0
    original=definitions['Change']
    branches=[]
    constraints = state.get("constraints") or {}
    source = {"const":user} if 0 < len(user) <= 500 else original["properties"]["source_text"]
    for field,value in [('budget',budget),('brand',brand),('category',{'type':'string','maxLength':80}),
                        ('compatibility',compatibility),('condition',{'type':'string','enum':['new','used']})]:
        if field == "budget" and user and not constraints.get("budget") and not quoted_amounts(user):
            continue
        if field == "condition" and user:
            allowed = [condition for condition in value["enum"] if supports_condition(condition, user, user)]
            if not allowed:
                continue
            value = {"enum":allowed}
        if field == "compatibility":
            if (re.search(r"手机|iPhone",user,re.I) and not constraints.get("compatibility")
                    and not (is_phone_case(user) or is_phone_case(constraints.get("category") or "")
                             or re.search(r"适配|适用|兼容|专用|配件|保护套|保护膜|充电器|耳机套|表带|替换头|镜头盖|给.{1,18}配",user))):
                continue
            device = {"type":"string","minLength":1,"maxLength":80}
            value = {"anyOf":[obj({"brand":device,"model":device},["brand"]),
                              obj({"model":device},["model"])]}
        properties={**original['properties'],'field':{'const':field},'op':{'const':'set'},'value':value,'source_text':source}
        branches.append({'type':'object','additionalProperties':False,'properties':properties,
                         'required':['field','value','source_text']})
    removable = [field for field in constraints if not user or supports_removal(field, user)]
    if removable or "state" not in payload:
        remove={**original['properties'],'op':{'const':'remove'},'value':{'type':'null'},'source_text':source}
        if removable:
            remove['field']={'enum':removable}
        branches.append(obj(remove,['field','op','value','source_text']))
    definitions['Change']={'oneOf':branches}
    if stage=='update_plan':
        schema = obj({"update":delta, "decision":decision}, ["update","decision"])
        if (jd_search and state.get("query") and jd_phones.HANDSET_CATEGORY.search(constraints.get("category") or "")
                and not requests_restart(user)):
            # Choosing the handset-only tool for an existing handset task preserves its filters.
            # Keep ordinary goal changes available to all the other decisions.
            # This catalog has handsets only. Accessory compatibility has no meaning here,
            # and carrying forward an existing budget needs no new monetary proposal.
            handset_changes = []
            handset_fields = set(removable)
            for branch in branches:
                field = branch["properties"]["field"].get("const")
                if field == "compatibility" or (field == "budget" and not quoted_amounts(user)):
                    continue
                if field == "category" and not re.search(r"手机|智能机|功能机|iPhone", user, re.I):
                    continue
                handset_changes.append(branch)
                if field:
                    handset_fields.add(field)
            changes = {**delta["properties"]["changes"], "items":{"oneOf":handset_changes},
                       "maxItems":len(handset_fields)}
            continuation = {**delta, "required":["query"], "properties":{
                **delta["properties"], "query":{"type":"string","minLength":1,"maxLength":300},
                "new_topic":{"const":False}, "changes":changes}}
            others = {"oneOf":[choice for choice in choices if choice is not jd_search]}
            schema = {"oneOf":[obj({"decision":jd_search, "update":continuation}, ["decision","update"]),
                               obj({"decision":others, "update":delta}, ["decision","update"])]}
    elif stage=='update':schema=delta
    else:schema=decision
    schema['$defs']=definitions
    return schema
