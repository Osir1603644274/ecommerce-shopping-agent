"""Startup work is explicit, separate from user turns, and keeps commerce live."""
import asyncio,os,time
from .ann import FAST_DATA
from .assets import Catalog, dump
from .commerce import enabled as commerce_enabled, enrich
from .core import fresh_state
from .latency import bm25, cancel_pending
from .runtime import GPU_QUEUE,compact_state
from .worker_pool import get_pool


async def prewarm_models():
    pool=get_pool();pool.prewarm_status='warming'
    directory=FAST_DATA/'startup'/str(os.getpid());directory.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    fast=os.environ.get("SEARCH_AGENT_V2_LOW_LATENCY")=="true"
    product={'id':'system-warmup','title':'模型预热商品','brand':'','categories':[]}
    requests=[{'stage':'update_plan','payload':{'user':'你好。','state':compact_state(fresh_state()),
                'evidence':{}}},
              {'tool':'recall','query':'手机','dense_only':fast},
              {'tool':'ce','query':'手机','products':[product]}]
    if not fast:
        requests.insert(2, {'tool':'colbert','query':'手机','products':[product]})
    lexical=asyncio.create_task(bm25('手机')) if fast else None
    try:
        async with GPU_QUEUE:
            for i,request in enumerate(requests):
                name=request.get('tool') or request.get('stage')
                pool.prewarm_phase=name
                source=directory/f'{i+1}-{name}.input.json';target=directory/f'{i+1}-{name}.output.json'
                dump(source,request)
                await pool.run(source,target)
        if lexical:
            ids, _ = await lexical
            if ids and commerce_enabled():
                pool.prewarm_phase = "commerce_quote"
                try:
                    catalog = Catalog()
                    try:
                        rows = catalog.get(ids[:8])
                    finally:
                        catalog.close()
                    await asyncio.wait_for(enrich(rows), timeout=2.8)
                except Exception as exc:
                    dump(directory/"quote-warmup.json", {"status":"skipped","error":type(exc).__name__})
        pool.prewarm_status='ready';pool.prewarm_phase=None
        dump(directory/'status.json',{'status':'ready','system_warmup':True,'seconds':time.perf_counter()-started,'model_loads':pool.model_loads})
    except asyncio.CancelledError:
        pool.prewarm_status='cancelled';raise
    except Exception as exc:
        pool.prewarm_status='failed';pool.prewarm_phase=None
        dump(directory/'status.json',{'status':'failed','system_warmup':True,'error':type(exc).__name__+': '+str(exc)[:400],'seconds':time.perf_counter()-started})
    finally:
        if lexical:
            cancel_pending((lexical,))
