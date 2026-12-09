"""Owner-bound, cancellable local SearchAgent jobs using existing TaskState CAS."""
from __future__ import annotations
import asyncio
import copy
import hashlib
import secrets
import time
import json
import re
from contextlib import AsyncExitStack, asynccontextmanager, suppress
import os

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import commerce_workspace as ws
from .browser_ids import browser_ids
from ..task_state import create_task_state, get_task_state, update_task_state, TaskStateCreateRequest, TaskStatePatchRequest
from ..search_agent_v2.assets import DATA
from ..search_agent_v2.item_ids import item_id, upgrade_ids
from ..search_agent_v2.commerce import enabled as commerce_enabled
from ..search_agent_v2.core import fresh_state
from ..search_agent_v2.runtime import recall_pool, run_turn
from ..search_agent_v2.telemetry import InteractionLog, record_event, span, trace_changed
from ..search_agent_v2.purchase_history import purchase_subject, purchase_turn
from ..search_agent_v2.tool_worker import replay_cases
from ..search_agent_v2 import turn_trace
from ..search_agent_v2.checkpoint import Checkpoint, claim, remember_publication, recover_publication
from ..search_agent_v2.conversation_store import GuideArchive, account
from ..task_state import restore_search_task


async def import_account_windows():
    prefix = "commerce:workspace:" + (ws.auth.settings.commerce_workspace_epoch + ":" if ws.auth.settings.commerce_workspace_epoch else "")
    keys = set()
    for suffix in ("", ":history"):
        async for raw in ws.auth._redis().scan_iter(match=prefix+"user:*:search-agent-v2"+suffix):
            key = raw.decode() if isinstance(raw, bytes) else raw
            keys.add(key.removesuffix(":history"))
    for key in keys:
        owner = account(key)
        if owner:
            current = await ws._load(key)
            past = await ws._load(key+":history") or {}
            await asyncio.to_thread(GuideArchive().import_windows, owner,
                                    [current,*past.get("conversations",[])], DATA/"jobs")

@asynccontextmanager
async def worker_lifespan(app):
    from ..search_agent_v2.worker_pool import get_pool
    warmup=None
    if ws.auth.settings.commerce_demo_enabled:
        await import_account_windows()
    if os.environ.get('SEARCH_AGENT_V2_PREWARM')=='true':
        from ..search_agent_v2.warmup import prewarm_models
        get_pool().prewarm_status='warming'
        warmup=asyncio.create_task(prewarm_models())
    try:yield
    finally:
        if warmup and not warmup.done():
            warmup.cancel()
            with suppress(asyncio.CancelledError):await warmup
        await get_pool().close()


router = APIRouter(prefix="/api/commerce-demo/search-agent-v2", tags=["SearchAgent v2"], lifespan=worker_lifespan)
_jobs: dict[str, asyncio.Task] = {}
_drafts: dict[str,str] = {}
_progress_events: dict[str,list[dict]] = {}
_completions: dict[str,asyncio.Future] = {}
_changes: dict[str, asyncio.Event] = {}
_trace_revisions: dict[str, int] = {}


def notify_stream(job):
    previous = _changes.get(job)
    if previous is not None:
        _changes[job] = asyncio.Event()
        previous.set()


@router.get('/model-readiness')
async def model_readiness():
    from ..search_agent_v2.worker_pool import get_pool
    pool=get_pool()
    return {'status':pool.prewarm_status,'phase':pool.prewarm_phase,
            'ready':pool.prewarm_status in ('ready','on_demand'),'modelLoads':pool.model_loads}


class TurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1,max_length=1500)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,80}$")
    replay_id: str | None = Field(default=None,max_length=60)


class SelectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: str = Field(min_length=1, max_length=100)
    jobId: str = Field(pattern=r"^[a-f0-9]{32}$")
    docid: str = Field(pattern=r"^(?:kuaisearch:)?[1-9][0-9]{0,11}$")
    quantity: int = Field(default=1, ge=1, le=20)
    conversationId: str = Field(pattern=r"^[a-f0-9]{32}$")
    historical: bool = False


class ConversationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: str = Field(min_length=1,max_length=100)


def conversation_item(state):
    history = ((state.get("result") or {}).get("state") or {}).get("history",[])
    title = next((m["content"] for m in history if m.get("role")=="user"), state.get("message") or "新对话")
    return dict(taskId=state["taskId"],title=title[:60],updatedAt=state.get("updatedAt",0),status=state["status"])


async def archive_conversation(key, state):
    if not state or not state.get("result"): return
    hkey=key+":history"
    async with ws._lock(hkey):
        history=await ws._load(hkey) or {"conversations":[]}
        rows=[r for r in history["conversations"] if r["taskId"]!=state["taskId"]]
        history["conversations"]=[copy.deepcopy(state),*rows][:40]
        await ws._save(hkey,history)


def retire_selection(workspace):
    workspace.update(selection=None, selectionId=None, selectionSource=None, checkout=None)


async def matching_product(state,docid):
    from ..search_agent_v2.commerce import publishable_offer, selected_product
    from ..search_agent_v2.assets import Catalog
    from ..search_agent_v2.core import filter_product
    product=await selected_product(docid)
    requirements=(state.get('result') or {}).get('state') or {}
    constraints=requirements.get('constraints') or {}
    resolved={}
    if constraints.get('brand') or constraints.get('category'):
        catalog=Catalog()
        try:resolved=catalog.resolve(constraints)
        finally:catalog.close()
    status,reasons=filter_product(product,constraints,resolved,query=requirements.get('query') or '')
    product.update(match_status=status, match_reasons=reasons)
    if status == 'conflict':
        raise HTTPException(409,'当前报价或商品信息与需求冲突，请调整条件或重新搜索')
    if not publishable_offer(product):
        reason = (product.get('commerce') or {}).get('reason') if status == 'match' else None
        raise HTTPException(409,reason or '当前未能核验该商品符合需求且可购买，请重新搜索')
    return product


async def adopt_guest(base, key, workspace):
    """Move this browser's completed guest search once; never import another user's state."""
    guest_key, user_key = base + ":guest:search-agent-v2", key + ":search-agent-v2"
    if not await ws._load(guest_key):
        return False
    async with ws._lock(guest_key):
        async with ws._lock(user_key):
            guest, user = await ws._load(guest_key), await ws._load(user_key)
            if any(s and s.get("status") in ("running", "paused") for s in (guest, user)):
                raise HTTPException(409, "请先完成或取消搜索，再切换账户")
            # Completed guest archives are adopted once too, including when the
            # current guest tab is an empty new conversation.
            guest_history=await ws._load(guest_key+":history")
            await asyncio.to_thread(GuideArchive().import_windows, account(user_key),
                                    [guest,*(guest_history or {}).get("conversations",[])],DATA/"jobs")
            if guest_history:
                async with ws._lock(user_key+":history"):
                    existing=await ws._load(user_key+":history") or {"conversations":[]}
                    rows=guest_history["conversations"]+existing["conversations"]
                    unique={}
                    for row in rows: unique.setdefault(row["taskId"],row)
                    await ws._save(user_key+":history",{"conversations":list(unique.values())[:40]})
                await ws.auth._redis().delete(guest_key+":history")
            if not guest or guest.get("result") is None:
                return False
            await ws._save(user_key, guest)
            await ws.auth._redis().delete(guest_key)
            return True


async def identity(request, response):
    key, workspace, _ = await ws._identity(request,response)
    return key+":search-agent-v2", workspace


async def fresh():
    task = await create_task_state(TaskStateCreateRequest(task_type="search_agent_v2",goal="购物证据检索与多轮决策",
                         domain_state={"searchAgentV2":fresh_state()}))
    return {"taskId":task.task_id,"status":"idle","jobId":None,"events":[],"result":None,"replayId":None}


async def load_or_create(key):
    state = await ws._load(key)
    if state is None:
        state = await fresh()
        await ws._save(key,state)
    return state


async def resume_task(key, state):
    task = await get_task_state(state["taskId"])
    if task is None and account(key):
        saved = await asyncio.to_thread(GuideArchive().read, account(key), state["taskId"])
        if saved:
            task = await restore_search_task(saved)
    return task


async def publish(key, state):
    if account(key) and state.get("status") == "completed":
        await asyncio.to_thread(GuideArchive().save, account(key), state)
    await ws._save(key, state)


async def historical_quote(key, task, text, directory, started):
    """Resolve an explicit turn and card number against the owner's original display order."""
    from ..search_agent_v2.requirements import reference_ordinals
    match = re.search(r"第([1-9][0-9]{0,5}|[一二三四五六七八九十])轮", text)
    if not account(key) or not match or not re.search(r"多少钱|价格|报价|有货|库存", text):
        return None
    indices = reference_ordinals(text[match.end():])
    if len(indices) != 1:
        return None
    number = reference_ordinals("第"+match[1]+"款")[0]
    cards = await asyncio.to_thread(GuideArchive().turn_cards,account(key),task.task_id,number)
    saved = next((p for i,p in enumerate(cards,1) if p.get("display_index",i)==indices[0]),None)
    from ..search_agent_v2.commerce import selected_product, verified_offer
    from ..search_agent_v2.presentation import finish_turn
    from ..search_agent_v2.contracts import Decision
    reply = "这轮记录中没有找到这个编号的商品。"
    if saved and saved.get("price_source") == "jd_phone_dataset":
        reply = f"第{number}轮第{indices[0]}款「{saved['title']}」的历史采集价为 ¥{saved['price_cents']/100:,.2f}。京东手机库没有实时库存。"
    elif saved:
        try:
            product = await selected_product(item_id(saved["id"]))
            reply = (f"第{number}轮第{indices[0]}款「{product['title']}」当前本地演示价为"
                     f"¥{product['price_cents']/100:.2f}，可用库存 {product['commerce']['available']} 件。"
                     if verified_offer(product) else f"「{saved['title']}」目前没有可核验的可购买报价。")
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            reply = f"「{saved['title']}」目前无法核验最新报价。"
    return finish_turn(copy.deepcopy(task.domain_state["searchAgentV2"]),text,directory,
                       Decision(action="answer",text=reply),{},started,merged=False,
                       answer_mode="historical_quote",tool_count=int(bool(saved)))


def public(state):
    from ..search_agent_v2.commerce import enabled, publishable_offer
    result = state.get("result")
    notice = None
    if state.get("restoredConversation"):
        notice="已恢复这段对话。历史回答保留当时内容，候选商品已重新核对当前演示报价。"
    if state.get("archivedPrices"):
        notice="已恢复这段对话。价格和库存为当时记录，选择商品时重新核验。"
    jd_catalog = result and result.get("commerce_mode") == "jd_phone_dataset"
    if jd_catalog and notice:
        notice = "已恢复这段对话。京东手机价格为数据集采集时的记录。"
    if enabled() and result and not jd_catalog and result.get("commerce_mode") != "local_offers_v1":
        # A previous read-only deployment used a DIFFERENT simulated price.
        # Keep its history for reference, but never republish its priced cards.
        result = {**result, "products": [], "state": {**result["state"], "evidence": {}}}
        notice = "历史回答中的演示价格已过期。请发起新一轮搜索或读取商品，核对当前交易报价。"
    if result:
        if enabled() and not jd_catalog:
            result = {**result, "products": [p for p in result.get("products", []) if publishable_offer(p)]}
        result_state = result.get("state") or {}
        if "_recall_pool" in result_state:
            result = {**result, "state": {key: value for key, value in result_state.items() if key != "_recall_pool"}}
        result = {**result,"trace":[{key: t[key] for key in ("counts", "query", "addback", "din", "scope") if key in t} for t in result.get("trace",[])]}
    events = state.get("events", [])
    if state.get("status") == "running":
        events = _progress_events.get(state.get("jobId"), events)
    return browser_ids({**state,"result":upgrade_ids(result),"events":events,"commerceEnabled":enabled(),"notice":notice,
        "canPause":state.get("status") == "running" and not purchase_subject(state.get("message") or ""),
        "traceRevision":_trace_revisions.get(state.get('jobId'), 0),
        "draft":_drafts.get(state.get('jobId')) if state.get('status')=='running' else None})


@router.get("/state")
async def status(request: Request, response: Response, wait_job: str | None = None):
    key, _ = await identity(request,response)
    return await current_snapshot(key, wait_job)


def _register(released, key, job, body, task, purchase, checkpoint, handle):
    _completions[job] = asyncio.get_running_loop().create_future()
    _changes[job] = asyncio.Event()
    with checkpoint.activate():
        worker = asyncio.create_task(execute_after_release(released,key,job,body,task,purchase))
    _jobs[job] = worker
    def cleanup(done):
        handle.close()
        # A cancellation before the coroutine enters its try/finally still releases ownership.
        if _jobs.get(job) is done:
            _jobs.pop(job, None)
            _completions.pop(job, None)
            changed = _changes.pop(job, None)
            if changed:
                changed.set()
    worker.add_done_callback(cleanup)


async def _recover(key, state, task, *, explicit=False):
    job = state["jobId"]
    if not task or not re.fullmatch("[a-f0-9]{32}", job or ""):
        return False
    try:
        body = TurnInput(message=state["message"], request_id=state["requestId"], replay_id=state.get("replayId"))
    except (KeyError, ValueError):
        return False
    # Orders need a live login. Never save or reconstruct a previous user's bearer.
    if purchase_subject(body.message):
        return False
    checkpoint = Checkpoint(DATA/"jobs"/job, key, task, body)
    if not checkpoint.matches():
        return False
    if job in _jobs or len(_jobs) >= 4:
        if explicit:
            raise HTTPException(409, "等待原任务释放或模型队列空闲")
        return True
    handle = claim(checkpoint.directory)
    if handle is None:
        if explicit:
            raise HTTPException(409, "原任务仍在执行")
        return True
    try:
        state.update(status="running", error=None)
        await ws._save(key, state)
        record_event(checkpoint.directory, "checkpoint_resumed",
                     reason="user_resume" if explicit else "process_restart")
        released = asyncio.Event()
        _register(released, key, job, body, task, None, checkpoint, handle)
        released.set()
    except BaseException:
        handle.close()
        raise
    return True


async def current_snapshot(key, wait_job=None):
    state = await ws._load(key)
    if state and state["status"] == "running" and state["jobId"] == wait_job:
        completion = _completions.get(wait_job)
        if completion is not None:
            try:
                return public(await asyncio.wait_for(asyncio.shield(completion), timeout=1.0))
            except asyncio.TimeoutError:
                state = await ws._load(key)
    if state and not (state["status"] == "running" and state["jobId"] not in _jobs):
        return public(state)
    if state and re.fullmatch("[a-f0-9]{32}", state["jobId"] or ""):
        await recover_publication(DATA/"jobs"/state["jobId"], key, ws.auth._redis(), ws._UNLOCK)
    for attempt in range(4):
        try:
            async with ws._lock(key):
                state = await load_or_create(key)
                if state["status"] == "running" and state["jobId"] not in _jobs:
                    task = await get_task_state(state["taskId"])
                    committed = task.domain_state.get("searchAgentV2LastResult",{}) if task else {}
                    if committed.get("jobId") == state["jobId"]:
                        state.update(status="completed",result=committed["result"],error=None,
                                     taskRevision=task.revision,updatedAt=time.time())
                    elif await _recover(key, state, task):
                        return public(state)
                    else:
                        state.update(status="failed",error="未能验证上轮检查点或需要重新登录，请重新发送")
                    await publish(key,state)
                    InteractionLog(DATA/"jobs"/state["jobId"]).finish(state["status"], recovered_after_restart=True,
                        task_state_committed=state["status"]=="completed",published=state["status"]=="completed",
                        error=state.get("error"),answer=((state.get("result") or {}).get("decision") or {}).get("text"))
            return public(state)
        except HTTPException as exc:
            if exc.status_code != 409 or attempt == 3:
                raise
            await asyncio.sleep(.1)


@router.get("/events/{job}")
async def turn_events(job: str, request: Request, response: Response):
    key, _ = await identity(request, response)
    state = await ws._load(key)
    if not state or state.get("jobId") != job:
        raise HTTPException(404, "未找到本轮对话")
    completion = _completions.get(job)

    def frame(kind, data):
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return f"event: {kind}\ndata: {payload}\n\n"

    async def stream():
        while job in _changes and job in _jobs and completion and not completion.done():
            changed = _changes[job]
            yield frame("progress", {"jobId": job, "events": _progress_events.get(job, []),
                                     "draft": _drafts.get(job), "traceRevision": _trace_revisions.get(job, 0)})
            while not changed.is_set():
                try:
                    await asyncio.wait_for(changed.wait(), timeout=10)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        final = (public(completion.result()) if completion and completion.done()
                 else await current_snapshot(key))
        if final.get("jobId") == job:
            yield frame("settled", final)
        else:
            yield frame("superseded", {"jobId": job})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/replays")
async def replays(request: Request, response: Response):
    await identity(request,response)
    return {"cases":[{"id":c["id"],"query":c["query"],"history_count":len(c["history"])} for c in replay_cases()]}


@asynccontextmanager
async def _publication_lock(key):
    async with AsyncExitStack() as stack:
        for attempt in range(6):
            try:
                await stack.enter_async_context(ws._lock(key))
                break
            except HTTPException as exc:
                if exc.status_code != 409 or attempt == 5:
                    raise
                await asyncio.sleep(.035)
        yield


def signal_completion(job, state):
    completion = _completions.get(job)
    if completion is not None and not completion.done():
        completion.set_result(state)
    notify_stream(job)


async def execute(key, job, body, task, purchase_request=None):
    directory = DATA/"jobs"/job
    journal = InteractionLog(directory)
    started = time.perf_counter()
    status, error, result = "superseded", None, None
    task_committed = published = False
    record_event(directory,"execution_started")
    from .. import backend_observer as observer
    from ..search_agent_v2.telemetry import save_record
    collection_context=observer.collect_job()
    collection=collection_context.__enter__()
    loop = asyncio.get_running_loop()
    def advance_trace():
        if job in _jobs:
            _trace_revisions[job] = _trace_revisions.get(job, 0) + 1
            notify_stream(job)
    def journal_changed(path):
        if path == directory:
            loop.call_soon_threadsafe(advance_trace)
    trace_token = trace_changed.set(journal_changed)
    async def progress(event):
        if job not in _jobs:
            return
        if event.get('status')=='draft':
            _drafts[job]=event.get('text','')[:1800]
            notify_stream(job)
            return
        if event.get('status') in ('running','draft-clear'):_drafts.pop(job,None)
        if event.get('status')!='draft-clear':
            _progress_events[job] = (_progress_events.get(job, []) + [event])[-80:]
        notify_stream(job)
    try:
        search_state = task.domain_state["searchAgentV2"]
        if "_recall_pool" not in search_state:
            previous = (task.domain_state.get("searchAgentV2LastResult") or {}).get("result") or {}
            pool = recall_pool(search_state["query"], previous.get("trace") or [])
            if pool:
                search_state = {**search_state, "_recall_pool": pool}
        search_state = upgrade_ids(search_state)
        if purchase_request:
            subject, token = purchase_request
            result = await purchase_turn(search_state, body.message, subject, token, directory, started)
        else:
            result = await historical_quote(key, task, body.message, directory, started)
        if result is None:
            options = {"fast_retrieval": True} if os.environ.get("SEARCH_AGENT_V2_LOW_LATENCY") == "true" else {}
            result = await run_turn(search_state, body.message, directory, progress, body.replay_id, **options)
        async with _publication_lock(key):
            current = await ws._load(key)
            if current["jobId"] != job or current["status"] != "running":
                return
            if key in ws._HELD_LOCKS.get():
                remember_publication(directory, key, ws._write_owner(key)[1])
            with span(directory,"task_state_commit"):
                committed_task = await update_task_state(task.task_id,TaskStatePatchRequest(expected_revision=task.revision,actor="agent",
                                             domain_state_patch={"searchAgentV2":result["state"],
                                                                  "searchAgentV2LastResult":{"jobId":job,"result":result}}))
            task_committed = True
            current.update(status="completed",result=result,error=None,taskRevision=committed_task.revision,
                           events=_progress_events.get(job, current["events"]))
            current["updatedAt"]=time.time()
            with span(directory,"publish_result"):
                await publish(key,current)
            signal_completion(job, current)
            published = True
            status = "completed"
    except asyncio.CancelledError:
        status, error = "cancelled", "已取消；本轮需求和结果未提交"
        async with _publication_lock(key):
            current = await ws._load(key)
            if current and current["jobId"] == job and current["status"] == "paused":
                status, error = "paused", None
            if current and current["jobId"] == job and current["status"] == "running":
                current.update(status="cancelled",error="已取消；本轮需求和结果未提交")
                await ws._save(key,current)
                signal_completion(job, current)
    except Exception as exc:
        status, error = "failed", f"{type(exc).__name__}: {str(exc)[:1000]}"
        if task_committed:
            # Keep the pending job recoverable. The state route republishes the
            # committed result, including its SQLite transaction, before returning it.
            status = "pending_publication"
            return
        async with _publication_lock(key):
            current = await ws._load(key)
            if current and current["jobId"] == job and current["status"] == "running":
                current.update(status="failed",error=f"{type(exc).__name__}: {str(exc)[:300]}")
                await ws._save(key,current)
                signal_completion(job, current)
    finally:
        trace_changed.reset(trace_token)
        _trace_revisions.pop(job, None)
        journal.finish(status, task_state_committed=task_committed, published=published, error=error,
                       answer=(result or {}).get("decision",{}).get("text"),
                       runtime_seconds=(result or {}).get("seconds"),wall_seconds=time.perf_counter()-started)
        _jobs.pop(job,None)
        _drafts.pop(job,None)
        _progress_events.pop(job,None)
        collection_context.__exit__(None,None,None)
        if collection:
            diagnostics={'calls':collection.calls,'totalCalls':collection.total_calls,
                'failedCalls':collection.failed_calls,'sumCallDurationMs':round(collection.duration_ms,2),
                'droppedCalls':max(0,collection.total_calls-len(collection.calls)),
                'scope':'本轮已接入的 Java HTTP 调用；SQL、缓存、事务为采样详情，不含后台消费者。累计时长可能包含并发，不能与墙钟时长相加。'}
            save_record(directory/'java-traces.json',diagnostics)
            # The answer and TaskState are already published. Diagnostic detail
            # hydration cannot hold the workspace lock or change business state.
            try:
                diagnostics['calls']=await observer.hydrate_calls(collection.calls)
                save_record(directory/'java-traces.json',diagnostics)
            except Exception:pass


async def _owned_conversations(key):
    current=await ws._load(key)
    history=(await ws._load(key+':history') or {}).get('conversations',[])
    return [row for row in [current,*history] if row]


async def _owned_conversation(key, task_id):
    for row in await _owned_conversations(key):
        if row['taskId'] == task_id:
            return row
    if account(key):
        saved = await asyncio.to_thread(GuideArchive().read, account(key), task_id)
        if saved:
            return saved
    raise HTTPException(404, '对话不存在')


@router.get('/diagnostics/agent/{task_id}')
async def agent_turns(task_id: str, request: Request, response: Response,
                      offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=80)):
    key, _ = await identity(request, response)
    conversation = await _owned_conversation(key, task_id)
    response.headers['Cache-Control'] = 'no-store'
    return await asyncio.to_thread(turn_trace.list_turns, DATA / 'jobs', conversation, offset, limit)


@router.get('/product-history/{task_id}')
async def product_history(task_id: str, request: Request, response: Response):
    key, _ = await identity(request, response)
    conversation = await _owned_conversation(key, task_id)
    if account(key):
        latest = conversation.get("jobId") if conversation.get("status") == "completed" else None
        history, batches = await asyncio.to_thread(GuideArchive().transcript,account(key),task_id,latest)
        if history:
            return browser_ids(upgrade_ids(dict(taskId=task_id,jobId=conversation.get("jobId"),history=history,batches=batches)))
    batches = await asyncio.to_thread(turn_trace.historical_lists, DATA / 'jobs', conversation)
    return browser_ids(upgrade_ids(dict(taskId=task_id, jobId=conversation.get('jobId'), batches=batches)))


@router.get('/diagnostics/agent/{task_id}/{job_id}')
async def agent_turn_detail(task_id: str, job_id: str, request: Request, response: Response, model_io: bool = False):
    key, _ = await identity(request, response)
    if not turn_trace.JOB_ID.fullmatch(job_id):
        raise HTTPException(404, '记录不存在')
    conversation = await _owned_conversation(key, task_id)
    directory = DATA / 'jobs' / job_id
    current = conversation if conversation.get('jobId') == job_id else None
    meta = await asyncio.to_thread(turn_trace.read_turn_metadata, directory)
    if (meta and meta.get('task_id') != task_id) or (not meta and current is None):
        raise HTTPException(404, '记录不存在')
    response.headers['Cache-Control'] = 'no-store'
    return await asyncio.to_thread(turn_trace.turn_detail, directory, meta, current, model_io)


@router.get('/diagnostics/{job_id}')
async def job_diagnostics(job_id:str,request:Request,response:Response):
    key,_=await identity(request,response)
    if not re.fullmatch(r'[a-f0-9]{32}',job_id):raise HTTPException(404,'记录不存在')
    directory=DATA/'jobs'/job_id
    owned=await _owned_conversations(key)
    owned_tasks={row['taskId'] for row in owned}
    try:meta=json.loads((directory/'interaction.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        previous=next((row for row in owned if row.get('jobId')==job_id),None)
        if previous is None:raise HTTPException(404,'记录不存在') from None
        meta={'task_id':previous['taskId'],'status':previous['status'],
              'runtime_seconds':(previous.get('result') or {}).get('seconds')}
    if meta.get('owner_ref')!=hashlib.sha256(key.encode()).hexdigest()[:24] and meta.get('task_id') not in owned_tasks:
        raise HTTPException(404,'记录不存在')
    try:java=json.loads((directory/'java-traces.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):java={'calls':[],'totalCalls':None,'scope':'此轮 Java 详情尚未保存或当时未启用记录；调用数量未知。'}
    response.headers['Cache-Control']='no-store'
    quote_events, timing = await asyncio.to_thread(turn_trace.diagnostic_events, directory)
    return {'jobId':job_id,'quoteEvents':quote_events,'retrievalSteps':timing,
        'status':meta.get('status'),'wallSeconds':meta.get('wall_seconds'),
        'runtimeSeconds':meta.get('runtime_seconds'),'java':java}


@router.get('/system/health')
async def instance_health(request:Request,response:Response):
    await identity(request,response)
    from ..settings import settings
    import httpx
    origins={**settings.backend_observer_instances,'gateway':settings.backend_base_url,'inventory':'http://127.0.0.1:18203'}
    async with httpx.AsyncClient(timeout=1.5,trust_env=False,follow_redirects=False) as client:
        async def check(name,origin):
            started=time.perf_counter()
            try:
                path='/actuator/health' if name=='inventory' else '/actuator/health/readiness'
                r=await client.get(origin.rstrip('/')+path)
                status='UP' if r.is_success and r.json().get('status')=='UP' else 'DOWN'
            except (httpx.HTTPError,ValueError):status='DOWN'
            return {'instance':name,'status':status,'latencyMs':round((time.perf_counter()-started)*1000,1)}
        rows=await asyncio.gather(*(check(name,origin) for name,origin in origins.items()))
    response.headers['Cache-Control']='no-store'
    return {'checkedAt':time.time(),'instances':rows,'model':await model_readiness(),
            'scope':'当前单机 Docker 实例探活；响应时间是本次健康请求耗时。'}


async def execute_after_release(released, key, job, body, task, purchase_request=None):
    try:
        await released.wait()
        await execute(key,job,body,task,purchase_request)
    except asyncio.CancelledError:
        InteractionLog(DATA/"jobs"/job).finish("cancelled",task_state_committed=False,published=False,
                                             error="请求开始执行前已取消")
        raise
    finally:
        _jobs.pop(job,None)
        _completions.pop(job,None)
        changed = _changes.pop(job, None)
        if changed:
            changed.set()


@router.post("/turn")
async def turn(body: TurnInput,request: Request,response: Response):
    purchase_request = None
    subject = purchase_subject(body.message)
    if subject:
        parent, workspace, session = await ws._identity(request, response)
        key = parent + ":search-agent-v2"
        purchase_request = (subject, session["accessToken"] if session else None)
    else:
        key, workspace = await identity(request,response)
    if not body.message.strip():
        raise HTTPException(422,"消息不能为空")
    if body.replay_id and body.replay_id not in {c["id"] for c in replay_cases()}:
        raise HTTPException(422,"未知历史回放案例")
    released=asyncio.Event()
    parent = key.removesuffix(":search-agent-v2")
    async with ws._lock(parent):
        workspace = await ws._load(parent)
        await ws._require_settled_checkout(request)
        old_run = await ws._load(parent + ":run")
        if old_run and old_run.get("status") not in {"completed", "ended"}:
            raise HTTPException(409, "请先完成或结束原导购任务")
        async with ws._lock(key):
            state = await load_or_create(key)
            if state.get("requestId") == body.request_id:
                return public(state)
            if account(key) and await asyncio.to_thread(GuideArchive().has_request,account(key),state["taskId"],body.request_id):
                raise HTTPException(409, "本条消息已保存，请刷新查看原轮次")
            if state["status"] in ("running", "paused"):
                raise HTTPException(409,"请先完成或取消当前任务")
            # Order support is a separate, read-only handoff until the owner
            # chooses an order and explicitly confirms a Java preview.
            text = body.message.strip()
            if not body.replay_id and (
                re.search(r"(?:我要|我想|申请|办理|帮我|怎么)(?:申请)?(?:退货|退款)|售后客服|转客服", text)
                or re.search(r"(?:买了|买的|收到了|已签收|拆封|这笔订单|刚下单).*(?:退[货款吗]?|售后)", text)
            ):
                if not account(key):
                    raise HTTPException(409, "请先登录，再咨询自己订单的售后。")
                view = public(state)
                cards = (view.get("result") or {}).get("products", [])
                return {**view, "handoff": {"to": "customer_support", "question": text,
                                            "productIds": [str(card["id"]) for card in cards]}}
            if len(_jobs) >= 4:
                raise HTTPException(429,"本地模型队列已满")
            task = await resume_task(key, state)
            if task is None:
                raise HTTPException(409,"任务已过期，请新建会话")
            if task.domain_state["searchAgentV2"].get("history") and state.get("replayId") != body.replay_id:
                raise HTTPException(409,"切换用户历史前请新建会话")
            retire_selection(workspace)
            await ws._save(parent, workspace)
            job = secrets.token_hex(16)
            state.pop("restoredConversation",None)
            state.pop("archivedPrices",None)
            state.update(status="running",jobId=job,requestId=body.request_id,events=[],error=None,replayId=body.replay_id,message=body.message)
            checkpoint = Checkpoint(DATA/"jobs"/job, key, task, body)
            checkpoint.initialize()
            await ws._save(key,state)
            InteractionLog(DATA/"jobs"/job).start(user=body.message, task_id=task.task_id,
                request_id=body.request_id,replay_id=body.replay_id,
                owner_ref=hashlib.sha256(key.encode("utf-8")).hexdigest()[:24])
            handle = claim(checkpoint.directory)
            if handle is None:
                raise HTTPException(409, "任务已在运行")
            _register(released, key, job, body, task, purchase_request, checkpoint, handle)
    # Register before unlocking so readers see an owned job; start its writes
    # only after the request has actually released its Redis lease.
    released.set()
    return public(state)


@router.post("/pause/{job_id}")
async def pause(job_id: str, request: Request, response: Response):
    key, _ = await identity(request,response)
    async with ws._lock(key):
        state = await ws._load(key)
        if not state or state.get("jobId") != job_id:
            raise HTTPException(404, "未找到本轮对话")
        if state["status"] != "running" or purchase_subject(state["message"]):
            raise HTTPException(409, "当前任务无法暂停")
        task = await get_task_state(state["taskId"])
        if task and (task.domain_state.get("searchAgentV2LastResult") or {}).get("jobId") == job_id:
            raise HTTPException(409, "任务已提交，请刷新查看")
        worker = _jobs.get(job_id)
        state.update(status="paused", error=None)
        await ws._save(key, state)
        record_event(DATA/"jobs"/job_id, "checkpoint_paused")
        signal_completion(job_id, state)
    if worker:
        worker.cancel()
    return public(state)


@router.post("/resume/{job_id}")
async def resume(job_id: str, request: Request, response: Response):
    key, _ = await identity(request,response)
    async with ws._lock(key):
        state = await ws._load(key)
        if not state or state.get("jobId") != job_id:
            raise HTTPException(404, "未找到本轮对话")
        if state["status"] != "paused":
            raise HTTPException(409, "只可继续已暂停的任务")
        if not await _recover(key, state, await get_task_state(state["taskId"]), explicit=True):
            raise HTTPException(409, "检查点已失效，请取消后重新发送")
    return public(state)


@router.post("/cancel")
async def cancel(request: Request,response: Response):
    key,_ = await identity(request,response)
    async with ws._lock(key):
        state = await load_or_create(key)
        if state["status"] not in ("running", "paused"):
            return public(state)
        task = await get_task_state(state["taskId"])
        if task and (task.domain_state.get("searchAgentV2LastResult") or {}).get("jobId") == state["jobId"]:
            raise HTTPException(409, "任务已提交，请刷新查看")
        job = _jobs.get(state["jobId"])
        state.update(status="cancelled",error="已取消；本轮需求和结果未提交")
        await ws._save(key,state)
        signal_completion(state["jobId"], state)
    # Release the Redis lease before the task's cancellation handler uses it.
    if job:
        job.cancel()
    return public(state)


@router.post("/reset")
async def reset(request: Request,response: Response):
    key,_ = await identity(request,response)
    parent = key.removesuffix(":search-agent-v2")
    async with ws._lock(parent):
        workspace = await ws._load(parent)
        await ws._require_settled_checkout(request)
        async with ws._lock(key):
            state = await load_or_create(key)
            if state["status"] in ("running", "paused"):
                raise HTTPException(409,"先取消当前运行")
            await archive_conversation(key,state)
            retire_selection(workspace)
            await ws._save(parent, workspace)
            state = await fresh()
            await ws._save(key,state)
    return public(state)


@router.get("/conversations")
async def conversations(request: Request,response: Response):
    key,_=await identity(request,response)
    state=await ws._load(key)
    saved=await ws._load(key+":history") or {"conversations":[]}
    rows=([state] if state else [])+[r for r in saved["conversations"] if not state or r["taskId"]!=state["taskId"]]
    items = {r["taskId"]:conversation_item(r) for r in rows if r.get("result") or r.get("message")}
    if account(key):
        for durable in await asyncio.to_thread(GuideArchive().windows,account(key)):
            row = items.setdefault(durable["taskId"],durable)
            row["title"] = durable["title"]
    return {"currentTaskId":state["taskId"] if state else None,
            "conversations":sorted(items.values(),key=lambda row:row["updatedAt"],reverse=True)}


@router.post("/conversations/activate")
async def activate(body: ConversationInput,request: Request,response: Response):
    key,_=await identity(request,response);parent=key.removesuffix(":search-agent-v2")
    async with ws._lock(parent):
        workspace=await ws._load(parent)
        await ws._require_settled_checkout(request)
        async with ws._lock(key):
            current=await load_or_create(key)
            if current["status"] in ("running", "paused"):raise HTTPException(409,"请先完成或取消当前搜索")
            if current["taskId"]==body.taskId:
                if current.get("result"):await resume_task(key,current)
                return public(current)
            saved=await ws._load(key+":history") or {"conversations":[]}
            target=next((r for r in saved["conversations"] if r["taskId"]==body.taskId),None)
            durable = None
            if account(key):
                durable = await asyncio.to_thread(GuideArchive().read,account(key),body.taskId)
                target = durable or target
            if target is None:raise HTTPException(404,"对话不存在或不属于当前账户")
            if await resume_task(key,target) is None:raise HTTPException(409,"这段任务已过期，请新建对话")
            await archive_conversation(key,current)
            target=upgrade_ids(target)
            # Historical answers stay historical; priced cards are refreshed
            # against today's authority before becoming selectable again.
            from ..search_agent_v2.commerce import enabled, enrich, publishable_offer
            from ..search_agent_v2.assets import Catalog
            from ..search_agent_v2.core import filter_product
            result=target.get("result")
            if durable:
                target["archivedPrices"] = True
            elif result and result.get("commerce_mode") != "jd_phone_dataset":
                saved_evidence=result["state"].get("evidence") or {}
                products=await enrich(list(saved_evidence.values()) or result.get("products",[]))
                catalog=Catalog()
                try:resolved=catalog.resolve(result["state"]["constraints"])
                finally:catalog.close()
                for p in products:
                    p["match_status"],p["match_reasons"]=filter_product(p,result["state"]["constraints"],resolved,
                                                                       query=result["state"].get("query") or "")
                result["products"]=[p for p in products if publishable_offer(p)] if enabled() else products
                result["state"]["evidence"]={p["id"]:p for p in products}
            target["updatedAt"]=time.time()
            target["restoredConversation"]=True
            retire_selection(workspace);await ws._save(parent,workspace)
            await ws._save(key,target)
    return public(target)


@router.post("/selection")
async def select(body: SelectionInput, request: Request, response: Response):
    parent, _, _ = await ws._identity(request, response)
    key = parent + ":search-agent-v2"
    from ..search_agent_v2.commerce import enabled, selected_product, verified_offer
    if not enabled():
        raise HTTPException(409, "本地交易模式未启用")
    async with ws._lock(parent):
        workspace = await ws._load(parent)
        await ws._require_settled_checkout(request)
        async with ws._lock(key):
            state = await ws._load(key)
            if (body.conversationId != workspace.get("conversationId") or not state
                    or state.get("status") in ("running", "paused")
                    or state.get("taskId") != body.taskId):
                raise HTTPException(409, "候选批次或会话已更新，请刷新后重新选择")
            if body.historical:
                if body.jobId == state.get("jobId"):
                    raise HTTPException(409, "请从当前轮次选择该商品")
                cards = (await asyncio.to_thread(GuideArchive().cards,account(key),body.taskId,body.jobId)
                         if account(key) else [])
                if not cards:
                    cards = await asyncio.to_thread(turn_trace.published_cards, DATA/"jobs", body.taskId, body.jobId)
            else:
                if state.get("status") != "completed" or state.get("jobId") != body.jobId:
                    raise HTTPException(409, "候选批次已更新，请刷新后重新选择")
                if (state.get("result") or {}).get("commerce_mode") != "local_offers_v1":
                    raise HTTPException(409, "旧候选尚未使用交易报价，请重新搜索或读取商品")
                cards = state["result"].get("products", [])
            product = next((p for p in cards
                            if p.get("price_source") != "jd_phone_dataset" and item_id(p["id"]) == item_id(body.docid)), None)
            if product is None:
                raise HTTPException(409, "该轮已展示的商品中没有这件商品")
            current = (await selected_product(item_id(body.docid)) if body.historical else
                       await matching_product(state,item_id(body.docid)))
            if not verified_offer(current):
                raise HTTPException(409, (current.get("commerce") or {}).get("reason") or "当前报价或库存无法核验")
            commerce = current.get("commerce") or {}
            if not commerce.get("purchasable") or (commerce.get("available") or 0) < body.quantity:
                raise HTTPException(409, commerce.get("reason") or "当前库存不足，请重新挑选")
            card = {"id": commerce["product_id"], "title": current["title"], "brand": current["brand"],
                    "category": next((x for x in reversed(current["categories"]) if x), "unknown"),
                    "priceMinor": current["price_cents"], "currency": commerce["currency"],
                    "available": commerce["available"], "purchasable": True,
                    "priceKind": current["price_source"], "catalogEligible": commerce["catalog_eligible"],
                    "sourceDocid": item_id(body.docid), "sourceRecordSha256": commerce["raw_sha256"]}
            # Server-owned browser selection; deliberately no fabricated CandidateScope.
            workspace["selection"] = {"product": card, "quantity": body.quantity}
            workspace["selectionId"] = secrets.token_urlsafe(24)
            workspace["selectionSource"] = {"kind": "search_agent_v2", "key": key,
                "taskId": body.taskId, "jobId": body.jobId, "docid": item_id(body.docid),
                "conversationId": body.conversationId}
            workspace["checkout"] = None
            await ws._save(parent, workspace)
    return ws._public(workspace)
