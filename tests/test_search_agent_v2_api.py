import asyncio
import json
import pytest
from fastapi import HTTPException
from agent.app.api import search_agent_v2 as api


def test_sse_reconnects_to_current_draft_and_only_finishes_on_commit(monkeypatch):
    job = "f" * 32
    running = {"status": "running", "jobId": job, "events": []}

    async def identity(request, response):
        return request, {}

    async def load(owner):
        return running if owner == "owner" else None

    monkeypatch.setattr(api, "identity", identity)
    monkeypatch.setattr(api.ws, "_load", load)

    async def scenario():
        monkeypatch.setattr(api, "_changes", {job: asyncio.Event()})
        monkeypatch.setattr(api, "_jobs", {job: asyncio.current_task()})
        monkeypatch.setattr(api, "_completions", {job: asyncio.get_running_loop().create_future()})
        monkeypatch.setattr(api, "_drafts", {})
        monkeypatch.setattr(api, "_progress_events", {job: [{"phase": "quote", "status": "running"}]})
        with pytest.raises(HTTPException) as error:
            await api.turn_events(job, "another-owner", None)
        assert error.value.status_code == 404
        stream = (await api.turn_events(job, "owner", None)).body_iterator
        await anext(stream)
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        assert not waiting.done()
        api._drafts[job] = "推荐先看"
        api.notify_stream(job)
        first = await asyncio.wait_for(waiting, 1)
        await stream.aclose()
        stream = (await api.turn_events(job, "owner", None)).body_iterator
        assert await anext(stream) == first
        api.signal_completion(job, {**running, "status": "completed"})
        final = await anext(stream)
        assert final.startswith("event: settled")
        assert json.loads(final.split("data: ", 1)[1])["draft"] is None
        with pytest.raises(StopAsyncIteration):
            await anext(stream)

    asyncio.run(scenario())


def test_waiting_status_returns_the_committed_job_immediately(monkeypatch):
    job = "1" * 32
    running = {"status": "running", "jobId": job, "events": []}

    async def identity(request, response):
        return "owner", {}

    async def load(key):
        return running

    monkeypatch.setattr(api, "identity", identity)
    monkeypatch.setattr(api.ws, "_load", load)

    async def scenario():
        completion = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(api, "_completions", {job: completion})
        waiter = asyncio.create_task(api.status(None, None, wait_job=job))
        await asyncio.sleep(0)
        assert not waiter.done()
        api.signal_completion(job, {**running, "status": "completed"})
        assert (await asyncio.wait_for(waiter, .5))["status"] == "completed"

    asyncio.run(scenario())


def test_job_does_not_write_before_request_releases_lock(monkeypatch,tmp_path):
    monkeypatch.setattr(api,"DATA",tmp_path)
    called=[]
    async def fake_execute(*args):called.append(args[1])
    monkeypatch.setattr(api,"execute",fake_execute)
    async def scenario():
        release=asyncio.Event()
        task=asyncio.create_task(api.execute_after_release(release,"owner","acceptance-gate",None,None))
        api._jobs["acceptance-gate"]=task
        await asyncio.sleep(0)
        assert not called
        release.set();await task
        assert called==["acceptance-gate"] and "acceptance-gate" not in api._jobs
        release=asyncio.Event()
        task=asyncio.create_task(api.execute_after_release(release,"owner","acceptance-cancel",None,None))
        api._jobs["acceptance-cancel"]=task
        await asyncio.sleep(0)
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass
        assert "acceptance-cancel" not in api._jobs and called==["acceptance-gate"]
    asyncio.run(scenario())


def test_public_scoped_search_publishes_without_fusion_metadata():
    trace = {"query": "苹果手机", "counts": {"union": 160}, "scope": "catalog", "candidate_ids": ["1"]}
    result = api.public({"status": "completed", "result": {"commerce_mode": "local_offers_v1", "trace": [trace]}})
    assert result["result"]["trace"] == [{"query": "苹果手机", "counts": {"union": 160}, "scope": "catalog"}]
