"""Thirty explicit development scenarios, not a claimed blind quality benchmark."""
from __future__ import annotations
import argparse
import copy
import json
import sqlite3

from .assets import DATA, dump
from .core import fresh_state, Delta, Decision, apply_delta, validate_citations, norm
from .runtime import compact_state


def fixtures():
    base = fresh_state()
    base.update(query="红色华为手机",constraints={"brand":{"include":["华为"],"exclude":[]},"budget":{"max_cents":100000},"category":"手机"},
                shown=["kuaisearch:1919651","kuaisearch:1795886","kuaisearch:1723509"])
    updates = [
        ("换绿色，其他不变", {"query":"绿色华为手机"}),
        ("预算不限制了", {"absent":"budget"}),
        ("预算改成2000元以下", {"max_cents":200000}),
        ("预算在1000到2000元之间", {"min_cents":100000,"max_cents":200000}),
        ("预算1500左右，不是硬上限", {"target_cents":150000,"no_max":True}),
        ("不要红色，换蓝色", {"query":"蓝色华为手机"}),
        ("改成苹果手机，其他要求不变", {"brand":"苹果"}),
        ("品牌不限了", {"absent":"brand"}),
        ("第一个和第三个哪个更适合我", {"references":[base["shown"][0],base["shown"][2]]}),
        ("第二个详细说说", {"references":[base["shown"][1]]}),
        ("不买手机了，找个保温杯", {"new_topic":True,"query_contains":"保温杯"}),
        ("还是红色的，预算不变", {"query":"红色华为手机","max_cents":100000}),
        ("预算改成800元以内，颜色换绿色", {"query":"绿色华为手机","max_cents":80000}),
        ("预算至少500元，上限仍然1000", {"min_cents":50000,"max_cents":100000}),
        ("先不用找了，谢谢", {"unchanged":True}),
    ]
    cases=[]
    for i,(text,expect) in enumerate(updates):
        cases.append({"id":f"update-{i+1:02}","stage":"update","payload":{"user":text,"state":compact_state(base)},"initial":copy.deepcopy(base),"expect":expect})
    for text, action in [("你好","answer"),("谢谢，暂时不用了","answer"),("帮我找华为手机","search"),
                         ("想买运动鞋","search"),("看看拖地的拖布","search"),("找个学生用保温杯","search"),
                         ("这个能配我的那台吗","clarify"),("把刚才那个给我看看","clarify")]:
        state=fresh_state()
        if action=="search":state["query"]=text
        cases.append({"id":f"plan-{len(cases)-14:02}","stage":"plan","payload":{"user":text,"state":compact_state(state),"evidence":{}},"expect":{"action":action}})
    db=sqlite3.connect('file:D:/agent-datasets/search-stage1-v1/catalog.sqlite?mode=ro',uri=True)
    raw=json.loads(db.execute("SELECT payload FROM documents WHERE docid='kuaisearch:1919651'").fetchone()[0]);db.close()
    evidence={"kuaisearch:1919651":{"id":"kuaisearch:1919651","title":raw["title"],"brand":raw["brand"],"categories":raw["categories"],"price_source":"SIMULATED_DEMO_V1","price_cents":90000,"match_status":"match","match_reasons":[]}}
    evaluations=[("推荐一台华为手机",evidence,1,"answer"),
                 ("这台华为nova12 Ultra实际能续航多少小时",evidence,0,"answer"),
                 ("华为手机1000以下",{},0,"answer"),
                 ("给我买的吸尘器找适配滤芯，但我没说过型号",{},1,"clarify"),
                 ("智能手表调音者防水",{},1,"search"),
                 ("智能手表调音者防水",{},0,"answer"),
                 ("这款手机标题里写了什么",evidence,1,"answer")]
    for i,(text,ev,remaining,action) in enumerate(evaluations,1):
        state=fresh_state();state["query"]=text
        cases.append({"id":f"evaluate-{i:02}","stage":"evaluate","payload":{"user":text,"state":compact_state(state),"evidence":ev,"remaining_searches":remaining,"remaining_tools":remaining,"searches":[]},"expect":{"action":action}})
    assert len(cases)==30
    dump(DATA/"regression-cases.json",{"purpose":"development regression; manually designed dialogue controls; not held-out test",
         "evidence":"Original KuaiSearch product 1919651 title; scenario price 900 yuan is synthetic",
         "cases":cases})
    dump(DATA/"regression-model-input.json",{"cases":[{"stage":c["stage"],"payload":c["payload"]} for c in cases]})


def assess(input_path=None, output_path=None, scope=None):
    cases=json.loads((DATA/"regression-cases.json").read_text(encoding="utf-8"))["cases"]
    outputs=json.loads((input_path or DATA/"regression-model-output.json").read_text(encoding="utf-8"))["results"]
    assert len(cases)==len(outputs)
    rows=[]
    for case,result in zip(cases,outputs):
        errors=[];value=result["output"];expected=case["expect"]
        try:
            if case["stage"]=="update":
                delta=Delta.model_validate(value)
                state=apply_delta(case["initial"],delta,case["payload"]["user"])
                cons=state["constraints"];budget=cons.get("budget",{})
                for k,v in expected.items():
                    okay=True
                    if k=="query":okay=norm(state["query"])==norm(v)
                    elif k=="query_contains":okay=v in state["query"]
                    elif k=="new_topic":okay=delta.new_topic==v
                    elif k=="absent":okay=v not in cons
                    elif k in ("min_cents","max_cents","target_cents"):okay=budget.get(k)==v
                    elif k=="no_max":okay=budget.get("max_cents") is None
                    elif k=="brand":okay=v in cons.get("brand",{}).get("include",[])
                    elif k=="references":okay=state["references"]==v
                    elif k=="unchanged":okay=not delta.changes and state["query"]==case["initial"]["query"]
                    if not okay:errors.append(k)
                if not delta.new_topic:
                    changed={c.field for c in delta.changes}
                    for field in case["initial"]["constraints"]:
                        if field not in changed and cons.get(field)!=case["initial"]["constraints"][field]:
                            # Pydantic may fill brand.exclude; compare semantic model below rather than raw null defaults.
                            from .core import Constraints
                            original=Constraints.model_validate(case["initial"]["constraints"]).model_dump(exclude_none=True)
                            if cons.get(field)!=original.get(field):errors.append("lost_"+field)
            else:
                decision=Decision.model_validate(value)
                validate_citations(decision,case["payload"].get("evidence",{}))
                if decision.action!=expected["action"]:errors.append("action")
        except (ValueError,KeyError,TypeError) as exc:
            errors.append(str(exc)[:400])
        rows.append({"id":case["id"],"pass":not errors,"errors":errors,"output":value,"expect":expected})
    report={"scope":scope or "30 development cases, first-attempt model output; not end-to-end success rate",
            "passed":sum(r["pass"] for r in rows),"total":len(rows),"rows":rows}
    dump(output_path or DATA/"regression-report.json",report)
    print(json.dumps({"passed":report["passed"],"total":report["total"],"failures":[r for r in rows if not r["pass"]]},ensure_ascii=False))
    return report


def guarded_replay():
    """Replay captured real outputs, NOT a new model run or a held-out test."""
    cases=json.loads((DATA/"regression-cases.json").read_text(encoding="utf-8"))["cases"]
    captured=json.loads((DATA/"regression-model-output.v3-firstpass.json").read_text(encoding="utf-8"))
    repair_cases=json.loads((DATA/"regression-repair-message-input.json").read_text(encoding="utf-8"))["cases"]
    repaired=json.loads((DATA/"regression-repair-message-output.json").read_text(encoding="utf-8"))["results"]
    repairs={c["id"]:r for c,r in zip(repair_cases,repaired)}
    results=[];audit=[]
    for case,result in zip(cases,captured["results"]):
        chosen=copy.deepcopy(result);notes=[];error=None;repair=False
        if case["stage"]=="update":
            for attempt in range(2):
                try:
                    delta=Delta.model_validate(chosen["output"])
                    apply_delta(case["initial"],delta,case["payload"]["user"])
                    chosen["output"]=delta.model_dump()
                    error=None;break
                except (ValueError,TypeError,KeyError) as exc:
                    error=str(exc)
                    if attempt or case["id"] not in repairs:break
                    chosen=copy.deepcopy(repairs[case["id"]]);repair=True
        results.append(chosen)
        audit.append({"id":case["id"],"used_captured_repair":repair,"code_notes":notes,"validation_error":error})
    path=DATA/"regression-guarded-replay-output.json"
    dump(path,{"results":results,"source":"v3 captured first-pass and v4 captured repair; current deterministic guard; no fresh inference","audit":audit})
    assess(path,DATA/"regression-guarded-replay-report.json",scope="Replay of captured v3/v4 development outputs with deterministic guards, NOT v6 model accuracy or end-to-end test")


if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("action",choices=["build","assess","replay"]);args=p.parse_args()
    {"build":fixtures,"assess":assess,"replay":guarded_replay}[args.action]()
