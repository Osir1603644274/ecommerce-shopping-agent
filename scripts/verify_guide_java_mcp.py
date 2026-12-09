"""Sequential read-only equivalence check against the selected local Java gateway."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import sys
import time

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
config_path = ROOT/"config/local-app.json"
os.environ["BACKEND_BASE_URL"] = (json.loads(config_path.read_text(encoding="utf-8-sig"))["gatewayUrl"]
                                 if config_path.is_file() else "http://127.0.0.1:8080")
if os.environ["BACKEND_BASE_URL"] != "http://127.0.0.1:8080":
    raise ValueError("Use the selected local Java gateway only")

from agent.app.api.browser_identity import _java
from agent.app.search_agent_v2.assets import Catalog
from agent.app.search_agent_v2.catalog_scope import predicates
from agent.app.search_agent_v2.commerce import _identities
from agent.app.search_agent_v2.guide_mcp import JavaTools, dispatch
from agent.app.search_agent_v2.java_mcp_server import build_app


@asynccontextmanager
async def loopback():
    key = secrets.token_hex(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(build_app(key), log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        client = JavaTools(port, key)
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("MCP service did not start")
                    await asyncio.sleep(.02)
            await client.discover()
            yield client
        finally:
            await client.close()
            server.should_exit = True
            await asyncio.wait_for(task, 10)


def fingerprint(rows):
    # Quote timestamps can differ even when all source IDs, stocks and prices match.
    stable = [{k:v for k,v in r.items() if k != "quotedAtMs"} if isinstance(r,dict) else r for r in rows]
    return hashlib.sha256(json.dumps(stable, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def compare(repeats, output):
    catalog = Catalog()
    filters = predicates(catalog, "苹果手机", {"brand":{"include":["苹果"]},
                         "budget":{"max_cents":100000},"category":"手机"})
    async with loopback() as client:
        try:
            ids = await _java("GET", "/api/products/guide-candidates", params=filters)
            if len(ids) < 10:
                raise ValueError("Fewer than 10 matching products")
            chosen = ids[:10]
            identities = _identities(catalog.get(chosen))
        finally:
            catalog.close()
        batches = [
            ("filter_products", {"filters":filters}, "GET", "/api/products/guide-candidates", {"params":filters}),
            ("get_products", {"product_ids":list(map(int,chosen))}, "POST", "/api/products/resolve",
             {"body":{"productIds":list(map(int,chosen))}}),
            ("get_offers", {"identities":identities}, "POST", "/api/products/resolve-sources",
             {"body":{"identities":identities, "includeOffers":True, "displayOnly":True, "nativeKeys":True}}),
            ("get_purchase_view", {"product_id":int(chosen[0])}, "GET", f"/api/products/{chosen[0]}/purchase-view", {})]
        report = {"scope":"sequential Java read tools only, no LLM, no order writes",
                  "filters":filters, "sampleIds":chosen, "repeats":repeats,"tools":{}}
        for name, arguments, method, path, kwargs in batches:
            samples=[]
            for i in range(repeats+1):
                sample={}
                for mode in (("direct","mcp") if i%2==0 else ("mcp","direct")):
                    start=time.perf_counter()
                    result = (await _java(method,path,**kwargs) if mode=="direct"
                              else await dispatch("java",client,name,arguments))
                    elapsed=(time.perf_counter()-start)*1000
                    rows=result if isinstance(result,list) else [result]
                    sample[mode]={"ms":round(elapsed,3),"count":len(rows),"digest":fingerprint(rows)}
                    if name=="get_offers" and not all(isinstance(row.get("offer"),dict) for row in rows):
                        raise ValueError("Missing offer")
                if i:
                    samples.append(sample)
            expected={"filter_products":len(ids),"get_products":10,"get_offers":10,"get_purchase_view":1}[name]
            entry={"equal":all(r["direct"]["digest"]==r["mcp"]["digest"] and r["mcp"]["count"]==expected
                               for r in samples),"samples":samples,"p95ms":{
                mode:sorted(r[mode]["ms"] for r in samples)[math.ceil(.95*len(samples))-1]
                for mode in ("direct","mcp")}}
            report["tools"][name]=entry
            print(name,entry["equal"],entry["p95ms"],flush=True)
            output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
        if not all(e["equal"] for e in report["tools"].values()):
            raise RuntimeError("Read results differ, see per-call fingerprints")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("--repeats",type=int,default=20,choices=range(1,51))
    args=parser.parse_args()
    if args.output.exists():
        parser.error("Use a new output path")
    asyncio.run(compare(args.repeats,args.output))
