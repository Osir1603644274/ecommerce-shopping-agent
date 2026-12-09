"""Sequential read-only Agent A/B. Fixed local model, alternating transports, no order writes."""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def configure():
    config_path = ROOT/"config/local-app.json"
    config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.is_file() else {}
    fast = Path(os.getenv("SEARCH_AGENT_V2_FAST_DATA","D:/agent-datasets/search-agent-v2-fast-20261110"))
    selected = json.loads((fast/"retrieval-eval/SELECTED.json").read_text(encoding="utf8"))
    os.environ.update(SEARCH_AGENT_V2_RUNTIME="persistent", SEARCH_AGENT_V2_LOW_LATENCY="true",
                      SEARCH_AGENT_V2_LLM_ENGINE="llama.cpp", SEARCH_AGENT_V2_PLANNING_LORA=(
                          os.getenv("SEARCH_AGENT_V2_PLANNING_LORA") or config["planningLoraPath"]),
                      SEARCH_AGENT_V2_MERGE_CALLS="true", SEARCH_AGENT_V2_FAST_DATA=str(fast),
                      SEARCH_AGENT_V2_ANN_NPROBE=str(selected["nprobe"]), SEARCH_AGENT_V2_ANN_CANDIDATES=str(selected["candidates"]),
                      SEARCH_AGENT_V2_QWEN=os.getenv("SEARCH_AGENT_V2_QWEN","D:/agent-datasets/search-agent-v2-commerce-20261110/qwen-small-shards"),
                      BACKEND_BASE_URL=config.get("gatewayUrl","http://127.0.0.1:8080"), COMMERCE_WORKSPACE_LOCAL_OFFERS_ENABLED="true",
                      COMMERCE_WORKSPACE_EXTERNAL_CATALOG_ENABLED="true")


async def quiet(event):
    pass


async def main(output, repeats):
    from verify_guide_java_mcp import loopback
    from agent.app.search_agent_v2 import guide_mcp, commerce
    from agent.app.search_agent_v2.core import fresh_state
    from agent.app.search_agent_v2.runtime import run_turn
    from agent.app.search_agent_v2.worker_pool import get_pool

    if not commerce.enabled():
        raise RuntimeError("Local offers disabled")
    out = Path(tempfile.mkdtemp(prefix="agent-java-paired-", dir=output))
    print(out, flush=True)
    question = "1000 元以下苹果手机"
    rows = []
    try:
        async with loopback() as client:
            guide_mcp._client = client
            for i in range(repeats+1):
                for mode in (("direct","mcp") if i%2==0 else ("mcp","direct")):
                    os.environ["GUIDE_JAVA_TRANSPORT"] = mode
                    directory = out/f"{i:02}-{mode}"
                    directory.mkdir()
                    result = await run_turn(fresh_state(),question,directory,quiet,fast_retrieval=True)
                    products = result["products"]
                    record = dict(pair=i, warmup=i==0, mode=mode, question=question,
                                  seconds=result["seconds"], answer=result["answer_mode"],
                                  modelCalls=sum("plan" in p["phase"] or "evaluate" in p["phase"]
                                                 for p in result["phase_timings"]),
                                  toolCalls=result["tool_calls"], limited=result["limited_stages"],
                                  constraints=result["state"]["constraints"],
                                  products=[[p["id"],p["price_cents"]] for p in products])
                    rows.append(record)
                    (out/"samples.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf8")
                    print(i, mode, round(result["seconds"],3), len(products), record["limited"], flush=True)
                    if not products or not all(0 <= p["price_cents"] <= 100000 for p in products):
                        raise ValueError("Invalid or empty result; inspect this turn before continuing")
    finally:
        guide_mcp._client=None
        await get_pool().close()
    pairs = [rows[i:i+2] for i in range(2,len(rows),2)]
    report = dict(question=question, pairs=len(pairs), warmups=2,
                  sameOrderedIdsAndPrices=sum(a["products"]==b["products"] for a,b in pairs),
                  sameToolCount=sum(a["toolCalls"]==b["toolCalls"] for a,b in pairs),
                  sameConstraints=sum(a["constraints"]==b["constraints"] for a,b in pairs),
                  limitedTurns=sum(bool(r["limited"]) for r in rows[2:]),
                  p95seconds={mode:sorted(r["seconds"] for r in rows[2:] if r["mode"]==mode)[math.ceil(.95*len(pairs))-1]
                              for mode in ("direct","mcp")})
    (out/"summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print(report, flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("--pairs",type=int,default=20,choices=range(1,31))
    options=parser.parse_args()
    configure()
    asyncio.run(main(options.output,options.pairs))
