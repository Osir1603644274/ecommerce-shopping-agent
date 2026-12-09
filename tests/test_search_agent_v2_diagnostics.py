import asyncio,hashlib,json
import httpx
import pytest
from fastapi import HTTPException,Response
from agent.app.api import search_agent_v2 as api
from agent.app import backend_observer as observer


def test_cache_hit_does_not_replay_old_gpu_timings(tmp_path):
    from agent.app.search_agent_v2 import telemetry, turn_trace
    result = {"identity":{"cached_candidates":True, "ann":{"encode_seconds":1.2,"vector_read_seconds":3}},
              "orchestration_timing":{"queue_seconds":.01}}
    telemetry.worker_steps(tmp_path,"手机","recall",result)
    steps = turn_trace.turn_detail(tmp_path, {}, None)["retrievalSteps"]
    assert [(r["step"],r["status"],r["seconds"]) for r in steps] == [
        ("recall_queue","complete",.01), ("encode","cached",None), ("vector_read","cached",None)]


def test_timeout_records_last_quote_stage_and_elapsed_time(tmp_path, monkeypatch):
    from agent.app.search_agent_v2 import phases, quote_trace, turn_trace
    async def slow(products):
        quote_trace.mark("source_verification")
        await asyncio.Future()
    async def run():
        async def progress(event):
            pass
        runner = phases.LocalPhases(tmp_path, progress)
        rows = await runner.quote([{"id":"p"}],timeout=.1)
        assert rows[0]["commerce"]["purchasable"] is False
    monkeypatch.setattr(phases,"commerce_enabled",lambda: True)
    monkeypatch.setattr(phases,"enrich",slow)
    asyncio.run(run())
    events = [e for e in turn_trace.read_events(tmp_path) if e["event"]=="quote_batch"]
    assert [e["stage"] for e in events] == ["queued","source_verification","cancelled"]
    assert events[-1]["lastStage"]=="source_verification"
    assert events[-1]["elapsedMs"] >= events[1]["elapsedMs"] >= 0


def test_historical_vector_read_and_transfer_stay_combined(tmp_path):
    from agent.app.search_agent_v2 import turn_trace
    result = {"trace":[{"query":"手机","identity":{"bm25_seconds":1.5,"ann":{"original_vector_seconds":2.8}}}]}
    (tmp_path/"result.json").write_text(json.dumps(result), encoding="utf-8")
    _, rows = turn_trace.diagnostic_events(tmp_path)
    assert [(r["step"],r["seconds"]) for r in rows] == [("bm25",1.5),("historical_vectors",2.8)]
    assert rows == turn_trace.turn_detail(tmp_path,{},None)["retrievalSteps"]


def test_job_detail_is_owner_bound_and_rejects_paths(monkeypatch,tmp_path):
    monkeypatch.setattr(api,'DATA',tmp_path)
    async def identity(*args):return 'owner-a',{}
    async def load(*args):return None
    monkeypatch.setattr(api,'identity',identity);monkeypatch.setattr(api.ws,'_load',load)
    job='a'*32;directory=tmp_path/'jobs'/job;directory.mkdir(parents=True)
    def metadata(owner):
        (directory/'interaction.json').write_text(json.dumps({'owner_ref':hashlib.sha256(owner.encode()).hexdigest()[:24],'status':'completed'}))
    metadata('owner-b')
    with pytest.raises(HTTPException) as exc:asyncio.run(api.job_diagnostics(job,None,Response()))
    assert exc.value.status_code==404
    metadata('owner-a')
    assert asyncio.run(api.job_diagnostics(job,None,Response()))['jobId']==job
    with pytest.raises(HTTPException):asyncio.run(api.job_diagnostics('../secret',None,Response()))


def test_async_collection_is_independent_and_aggregates_beyond_sample(monkeypatch):
    monkeypatch.setattr(observer.settings,'backend_observer_enabled',True)
    monkeypatch.setattr(observer.settings,'backend_observer_key','k'*40)
    ancestor=observer.Collection(closed=True)
    token=observer._current.set(ancestor)
    try:
        with observer.collect_job() as value:
            assert observer.observer_headers()
            for _ in range(34):observer.observe_response(httpx.Response(200),'POST','/api/products/resolve-sources',observer.begin_call())
            observer.observe_response(None,'POST','/api/products/resolve-sources',observer.begin_call())
            assert value.total_calls==35 and value.failed_calls==1 and len(value.calls)==30
        assert value.closed and observer._current.get() is ancestor and not ancestor.calls
    finally:observer._current.reset(token)
