"""Run the real personalized search tool on one sourced KuaiSearch replay."""
import asyncio
import json

from .assets import DATA,dump
from .runtime import LocalPhases,search
from .tool_worker import replay_cases


async def main():
    replay=replay_cases()[0]
    directory=DATA/"personalized-acceptance"
    async def progress(event):print(json.dumps(event),flush=True)
    phases=LocalPhases(directory,progress)
    products,pool,trace=await search(phases,replay["query"],{},[],replay["id"])
    assert len(products)==10 and trace["counts"]["colbert"]==100
    assert all(p["din_score"] is not None for p in trace["ranked100"])
    assert trace["din"]["replay"]["id"]==replay["id"]
    report={"status":"passed","scope":"real full-catalog personalized search tool, no LLM in this tool acceptance",
            "products":products,"pool_count":len(pool),"trace":trace}
    dump(directory/"result.json",report)
    print(json.dumps({"status":"passed","counts":trace["counts"]}),flush=True)


if __name__=="__main__":asyncio.run(main())
