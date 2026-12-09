"""Current shopping application. Historical local-life app remains in main.py."""
from contextlib import asynccontextmanager, suppress
import asyncio
from pathlib import Path
from fastapi import FastAPI
from .settings import settings
from .java_http import start_java_client, close_java_client

@asynccontextmanager
async def lifespan(app):
    tasks=[]
    stop=asyncio.Event()
    critic=None
    try:
        await start_java_client()
        from .search_agent_v2.guide_mcp import start_java_tools
        await start_java_tools()
        if settings.customer_support_agent_enabled:
            from .customer_support.model_client import initialize_client
            await initialize_client()
        if settings.catalog_workspace_enabled:
            from .catalog_service import get_catalog_service
            from .catalog_model_client import warm_startup
            await get_catalog_service().start()
            await warm_startup()
        if settings.evidence_critic_enabled:
            from .critic_queue import get_critic_queue
            critic=get_critic_queue()
            await critic.start()
        if settings.memory_bff_enabled and settings.memory_projection_client_enabled:
            from .memory_candidate_worker import run_memory_candidate_worker
            tasks.append(asyncio.create_task(run_memory_candidate_worker(stop)))
        if settings.web_query_intake_enabled:
            from .web_query_intake import get_web_query_intake_store
            await asyncio.to_thread(get_web_query_intake_store().stats)
        yield
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):await task
        if critic:await critic.stop(graceful=True)
        from .customer_support.model_client import close_client as close_support
        from .catalog_model_client import close_client as close_catalog
        await close_support()
        await close_catalog()
        if settings.catalog_workspace_enabled:
            from .catalog_service import get_catalog_service
            get_catalog_service().close()
        from .search_agent_v2.guide_mcp import close_java_tools
        await close_java_tools()
        await close_java_client()

app=FastAPI(title="拾物购物 Agent",version="2.0",lifespan=lifespan)
from .api.system import create_system_router
from .api.browser_identity import router as compatibility_router
from .api.commerce_workspace import router as workspace_router
from .api import commerce_controls, recommendation_workspace
from .api.commerce_support import router as support_router
from .api.commerce_capabilities import router as capabilities_router
from .api.search_agent_v2 import router as agent_router
from .backend_observer import BackendObserverMiddleware, router as observer_router
app.add_middleware(BackendObserverMiddleware)
# Historical dialogue state remains readable; only old engines' execution entrypoints are retired.
retired={'/api/commerce-demo/workspace/chat','/api/commerce-demo/workspace/run',
         '/api/commerce-demo/workspace/control/{operation}','/','/task-state-lab','/commerce-demo'}
from copy import copy
for router in (create_system_router(Path(__file__).parent/'static'), compatibility_router,
               workspace_router,support_router,capabilities_router,agent_router,observer_router):
    current=copy(router)
    current.routes=[route for route in router.routes if getattr(route,'path','') not in retired]
    app.include_router(current)
