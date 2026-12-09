"""Run two identical sets of six read-only phone turns with the local model and real tools."""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time

from verify_guide_agent_transport import ROOT, configure, quiet

TASKS = {
    "simple": ["京东有华为手机吗？"],
    "comparison": ["京东 3000 元以内适合打游戏的手机", "刚才推荐的前三款，哪款散热最好？"],
    "constraints": ["找苹果手机", "一千元以下", "适合打游戏的"],
}


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")


def load(path):
    return json.loads(path.read_bytes())


def fingerprint(paths):
    result = {}
    for path in paths:
        with path.open("rb") as f:
            result[str(path)] = hashlib.file_digest(f, "sha256").hexdigest()
    return result


def source_digest(paths):
    files={Path(k).relative_to(ROOT).as_posix():v for k,v in fingerprint(paths).items()}
    return hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()


def measure(p, result, prior, group, step, java_calls, mcp_calls):
    cards = result["products"]
    ids = [r["id"] for r in cards]
    state = result["state"]
    budget = state["constraints"].get("budget") or {}
    brands = (state["constraints"].get("brand") or {}).get("include") or []
    tools = result["tool_calls"]
    token = result.get("loaded_skill")
    jd = [load(q)["arguments"] for q in sorted(p.glob("jd-mcp-*.json"))]
    events = [json.loads(line) for line in (p/"events.jsonl").read_text(encoding="utf8").splitlines()]
    stages = [e["phase"] for e in events if e["event"] == "phase_started" and e.get("kind") == "llm"]
    plans = [load(p/f"{name}.output.json")["results"][0]["output"] for name in stages if "plan" in name]
    texts = result["decision"]["text"]
    checks = {"tool_budget": 0 < tools <= 4, "no_degradation": not result["limited_stages"],
              "has_products": bool(ids), "no_invented_condition": not state["constraints"].get("condition"),
              "no_condition_proposed": not any(c.get("field") == "condition" for plan in plans
                  for c in ((plan or {}).get("update") or {}).get("changes", [])),
              "no_condition_sent": all("condition" not in args for args in jd)}
    if group == "simple":
        checks.update(no_skill_or_wiki=not token and not (p/"phone-wiki.json").exists(),
                      single_query=tools == 1 and len(jd)==1 and jd[0].get("brand") == "华为",
                      only_huawei=all("华为" in r["brand"] for r in cards), one_model=len(stages)==1)
    elif group == "comparison":
        checks.update(skill=token=="phone-buying-guide" and result["skill_calls"]==1,
                      wiki=(p/"phone-wiki.json").is_file(), compared=any(s.endswith("phone_compare") for s in stages))
        if step==0:
            sources=result.get("phone_sources", [])
            checks.update(budget=budget.get("max_cents")==300000 and len(jd)==1 and jd[0].get("max_cents")==300000,
                          within_budget=all(0 <= r["price_cents"] <= 300000 for r in cards),
                          evidence=bool(sources) and result["answer_mode"]=="phone_compare" and
                          all(s["id"] in ids and s in cards[ids.index(s["id"])].get("wiki_sources",[]) and
                              s["value"] in texts and s["source_url"].startswith("https://") for s in sources),
                          no_hard_title_filter=len(jd)==1 and not jd[0].get("query"))
        else:
            expected=prior["shown"][:3]
            checks.update(preserved_order=len(expected)==3 and ids==expected and ["jd:"+a.get("id","") for a in jd]==expected,
                          explicit_insufficiency=result["answer_mode"]=="phone_insufficient" and "无法判断" in texts)
    else:
        traces=result["trace"]
        filters=[x.get("catalog_fields",{}) for x in traces]
        actual=[r["params"] for r in java_calls if r["path"]=="/api/products/guide-candidates"]
        checks.update(brand="苹果" in brands and all("苹果" in r["brand"] or "apple" in r["brand"].lower() for r in cards),
                      category=state["constraints"].get("category")=="手机",
                      new_search=bool(actual) and result["searches"]>=1 and any(t.get("scope")=="catalog" for t in traces),
                      filters=bool(filters) and all("苹果" in f.get("brands",[]) for f in filters) and
                      all("苹果" in f.get("brands",[]) for f in actual),
                      direct_or_mcp=bool(mcp_calls) == (os.environ["GUIDE_JAVA_TRANSPORT"]=="mcp"),
                      no_skill_or_wiki=not token and not jd)
        if step:
            checks.update(budget=budget.get("max_cents")==100000 and all(f.get("maxPrice")==100000 for f in filters)
                          and all(f.get("maxPrice")==["100000"] for f in actual),
                          within_budget=all(type(r["price_cents"]) is int and 0<=r["price_cents"]<=100000 for r in cards))
        if step==2:
            checks["purpose"]="游戏" in state["query"] and any("游戏" in t.get("query","") for t in traces)
    return dict(passed=all(checks.values()),checks=checks,failed=[k for k,v in checks.items() if not v],
                modelStages=stages,toolCalls=tools,skillCalls=result.get("skill_calls",0), searches=result["searches"],
                constraints=state["constraints"],query=state["query"],jdArgs=jd,plans=plans,
                products=[[r["id"],r["price_cents"]] for r in cards],answerMode=result["answer_mode"],
                seconds=result["seconds"],answer=texts)


def aggregate(rows):
    values=sorted(r["wallSeconds"] for r in rows)
    return dict(turns=len(rows),succeeded=sum(r["passed"] for r in rows),
                toolCalls=sum(r.get("toolCalls",0) for r in rows),skillCalls=sum(r.get("skillCalls",0) for r in rows),
                wallP95seconds=values[math.ceil(.95*len(values))-1],failures=[r["name"] for r in rows if not r["passed"]])


async def main(parent):
    from agent.app import java_http
    from agent.app.search_agent_v2 import guide_mcp, commerce, assets, prompts
    from agent.app.search_agent_v2.core import fresh_state
    from agent.app.search_agent_v2.runtime import run_turn
    from agent.app.search_agent_v2.worker_pool import get_pool
    if not commerce.enabled():
        raise RuntimeError("Java commerce disabled")
    out = Path(tempfile.mkdtemp(prefix="phone-loop-real-",dir=parent))
    print(out, flush=True)
    jd=ROOT/"jd-phone-backend"
    fast=Path(os.environ["SEARCH_AGENT_V2_FAST_DATA"])
    wiki=ROOT/"datasets/knowledge/jd-phone-guide"
    paths=[Path(os.environ["SEARCH_AGENT_V2_GGUF"]),Path(os.environ["SEARCH_AGENT_V2_PLANNING_LORA"]),
           assets.DB,assets.DATA/"catalog-v1.json",fast/"retrieval-eval/SELECTED.json",
           jd/"jd-phones.db",jd/"bin/jd-phone-mcp.exe",wiki/"index.json",*sorted((wiki/"models").glob("*.md")),
           ROOT/"agent/skills/phone-buying-guide/SKILL.md"]
    source_paths=[*sorted((ROOT/"agent/app/search_agent_v2").glob("*.py")), ROOT/"agent/app/java_http.py",
           Path(__file__).resolve(), ROOT/"scripts/verify_guide_agent_transport.py"]
    paths.extend(source_paths)
    baseline=source_digest(source_paths)
    frozen=fingerprint(paths)
    save(out/"manifest.json",dict(tasks=TASKS,model="Qwen3-4B-Instruct-2507, llama.cpp Q4_K_M; planning LoRA",
        version=prompts.VERSION,toolLimit=4,skillCountedSeparately=True,hashes=frozen,sourceSHA256=baseline,
        planningTemperature=0,readOnly=True,metric="nearest rank over measured turns, excluding warmup; failures included",
        note="Only local catalog turns depend on Java transport. JD calls use Go MCP in both arms."))
    java_calls,mcp_calls,rows=[],[],[]
    async def observe_java(request):
        args=request.url.params
        if request.url.path not in ("/api/products/guide-candidates","/api/products/resolve-sources","/api/products/resolve"):
            raise ValueError("Unexpected Java endpoint")
        java_calls.append(dict(path=request.url.path,params={k:args.get_list(k) for k in args},
                               batchSize=len(json.loads(request.content).get("identities",[])) if request.content else 0))
    async def observe_mcp(request):
        body=json.loads(request.content)
        if body["method"]=="tools/call":
            mcp_calls.append(body["params"]["name"])
    await java_http.start_java_client()
    java_http._client.event_hooks["request"].append(observe_java)
    try:
        os.environ["GUIDE_JAVA_TRANSPORT"]="mcp"
        await guide_mcp.start_java_tools()
        guide_mcp.java_tools().http.event_hooks["request"].append(observe_mcp)
        for mode in ("direct","mcp"):
            os.environ["GUIDE_JAVA_TRANSPORT"]=mode
            p=out/("warmup-"+mode)
            p.mkdir()
            r=await run_turn(fresh_state(),"1000 元以下苹果手机",p,quiet,fast_retrieval=True)
            print("warmup",mode,r["seconds"],len(r["products"]),flush=True)
        for index,(group,questions) in enumerate(TASKS.items()):
            for mode in (("direct","mcp") if index%2==0 else ("mcp","direct")):
                os.environ["GUIDE_JAVA_TRANSPORT"]=mode
                state=fresh_state()
                for step,user in enumerate(questions):
                    p=out/f"{mode}-{group}-{step}"
                    p.mkdir()
                    java_calls.clear()
                    mcp_calls.clear()
                    row=dict(name=p.name,mode=mode,group=group,step=step,user=user,passed=False,
                             sourceSHA256=source_digest(source_paths))
                    prior=state
                    start=time.perf_counter()
                    try:
                        r=await run_turn(state,user,p,quiet,fast_retrieval=True)
                        row["wallSeconds"]=time.perf_counter()-start
                        state=r["state"]
                        row.update(toolCalls=r["tool_calls"],skillCalls=r.get("skill_calls",0))
                        row.update(measure(p,r,prior,group,step,java_calls,mcp_calls))
                    except Exception as exc:
                        row.setdefault("wallSeconds",time.perf_counter()-start)
                        row.update(failed=[type(exc).__name__],error=str(exc)[:500])
                    row.update(java=list(java_calls),mcp=list(mcp_calls),sourceAfterSHA256=source_digest(source_paths))
                    if row["sourceSHA256"] != baseline or row["sourceAfterSHA256"] != baseline:
                        row["passed"]=False
                        row["failed"].append("source_changed")
                    rows.append(row)
                    save(out/"samples.json",rows)
                    print(row["name"],round(row["wallSeconds"],3),row.get("failed"),row.get("query"),flush=True)
    finally:
        await get_pool().close()
        await guide_mcp.close_java_tools()
        await java_http.close_java_client()
    after=fingerprint(paths)
    report={"changedFiles":[k for k in frozen if frozen[k]!=after[k]],"arms":{},"pairs":[]}
    for mode in ("direct","mcp"):
        arm=[r for r in rows if r["mode"]==mode]
        report["arms"][mode]=dict(allTurns=aggregate(arm),localJavaOnly=aggregate([r for r in arm if r["group"]=="constraints"]),
            taskSuccess={k:all(r["passed"] for r in arm if r["group"]==k) for k in TASKS})
    for key,questions in TASKS.items():
        for step in range(len(questions)):
            a,b=[r for r in rows if r["group"]==key and r["step"]==step]
            report["pairs"].append(dict(group=key,step=step,sameIdsAndPrices="products" in a and a["products"]==b.get("products"),
                sameConstraints="constraints" in a and a["constraints"]==b.get("constraints"),
                sameCalls="toolCalls" in a and a["toolCalls"]==b.get("toolCalls")))
    save(out/"summary.json",report)
    print(json.dumps(report, ensure_ascii=False),flush=True)
    if report["changedFiles"] or not all(r["passed"] for r in rows):
        raise SystemExit(1)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    configure()
    os.environ.pop("GUIDE_MCP_KEY",None)
    os.environ["SEARCH_AGENT_V2_GGUF"]="D:/agent-datasets/search-agent-overnight-20261110/models/qwen3-4b-instruct-2507-q4_k_m.gguf"
    os.environ["JD_PHONE_MCP_DB"]=str(ROOT/"jd-phone-backend/jd-phones.db")
    os.environ["JD_PHONE_MCP_BIN"]=str(ROOT/"jd-phone-backend/bin/jd-phone-mcp.exe")
    asyncio.run(main(args.output))
