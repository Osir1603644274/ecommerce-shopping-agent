"""Exercise process death, cancellation, receipts and owner isolation outside the live workspace."""
import asyncio
from contextlib import asynccontextmanager
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest
from fastapi import HTTPException

from agent.app.api import search_agent_v2 as api
from agent.app.search_agent_v2 import checkpoint as cp, runtime
from agent.app.search_agent_v2.core import fresh_state

JOB = "d"*32
OWNER = "test:guest:search-agent-v2"
BODY = api.TurnInput(request_id="r"*16, message="在京东找3000元以内的华为手机")


def task_fixture():
    return SimpleNamespace(task_id="task", revision=1, domain_state={"searchAgentV2":fresh_state()})


def running():
    return dict(taskId="task", jobId=JOB, requestId=BODY.request_id, message=BODY.message,
                status="running", events=[], result=None)


def run_child(root, use_go):
    """A process killed after the tool receipt and before the answer/TaskState commit."""
    directory = root/"jobs"/JOB
    owner = cp.claim(directory)
    assert owner
    checkpoint = cp.Checkpoint(directory, OWNER, task_fixture(), BODY)
    checkpoint.initialize()

    async def model(self, kind, request):
        self.sequence += 1
        output = {"update":{"query":"华为手机", "changes":[
            {"field":"brand", "value":{"include":["华为"]}, "source_text":"华为"},
            {"field":"budget", "value":{"max_cents":300000}, "source_text":"3000元以内"}]},
            "decision":{"action":"search", "tool":"jd.search_phones", "title_keyword":""}}
        return {"results":[{"output":output}]}

    async def fixture(action, query, constraints, indices, directory, offset, on_dispatch, **kwargs):
        on_dispatch()
        return [{"id": "jd:8", "title": "华为手机", "price_cents": 219900, "price_source": "jd_phone_dataset"}]

    async def progress(event):
        pass
    runtime.LocalPhases.run = model
    if not use_go:
        runtime.jd_phones.execute = fixture
    original = cp.record_event
    def inject(path, event, **details):
        original(path,event,**details)
        if event == "checkpoint_saved" and details["step"] == "jd.search_phones":
            os._exit(71)
    cp.record_event = inject
    with checkpoint.activate():
        asyncio.run(runtime.run_turn(fresh_state(), BODY.message, directory, progress))


def isolated(monkeypatch, tmp_path):
    state = running()
    task = task_fixture()
    commits = []

    @asynccontextmanager
    async def lock(key):
        yield
    async def read(key):
        return copy.deepcopy(state) if key == OWNER else None
    async def write(key, new):
        assert key == OWNER
        state.update(copy.deepcopy(new))
    async def get(tid):
        assert tid == task.task_id
        return task
    async def patch(tid, update):
        assert tid == task.task_id and update.expected_revision == task.revision
        commits.append(tid)
        task.revision += 1
        task.domain_state.update(update.domain_state_patch)
        return task
    async def identity(request,response):
        return request, {}
    monkeypatch.setattr(api,"DATA",tmp_path)
    monkeypatch.setattr(api,"identity",identity)
    monkeypatch.setattr(api.ws,"_load",read)
    monkeypatch.setattr(api.ws,"_save",write)
    monkeypatch.setattr(api.ws,"_lock",lock)
    monkeypatch.setattr(api,"get_task_state",get)
    monkeypatch.setattr(api,"update_task_state",patch)
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS","true")
    return state, task, commits


@pytest.mark.parametrize("use_go", [False, True])
def test_crash_after_search_reuses_plan_and_cards_without_redispatch(tmp_path, monkeypatch, use_go):
    if use_go and not all(Path("jd-phone-backend", name).exists() for name in ("bin/jd-phone-mcp.exe","jd-phones.db")):
        pytest.skip("local Go phone catalog not installed")
    state, task, commits = isolated(monkeypatch, tmp_path)
    script = "import runpy,sys,pathlib; runpy.run_path(sys.argv[1])['run_child'](pathlib.Path(sys.argv[2]),sys.argv[3]=='1')"
    process = subprocess.run([sys.executable,"-X","utf8","-c",script,__file__,str(tmp_path),str(int(use_go))],
                             timeout=45, capture_output=True)
    assert process.returncode == 71, process.stderr.decode(errors="replace")
    directory = tmp_path/"jobs"/JOB
    saved = json.loads((directory/"checkpoint-002.json").read_bytes())
    assert saved["result"]["rows"]
    if use_go:
        assert (directory/"jd-mcp-1.json").exists()
    async def unexpected(*args, **kwargs):
        raise AssertionError("confirmed step dispatched twice")
    monkeypatch.setattr(runtime.LocalPhases, "run", unexpected)
    monkeypatch.setattr(runtime.jd_phones, "execute", unexpected)
    async def scenario():
        assert (await api.current_snapshot(OWNER))["status"] == "running"
        assert (await api.current_snapshot(OWNER))["status"] == "running"
        await api._jobs[JOB]
        assert state["status"] == "completed", state.get("error")
        assert commits == ["task"]
        assert state["result"]["tool_calls"] == 1
        assert state["result"]["state"]["shown"] == [p["id"] for p in saved["result"]["rows"]]
        state.update(status="running", result=None)
        await api.current_snapshot(OWNER)
        assert state["status"] == "completed" and commits == ["task"]
    asyncio.run(scenario())
    events = [json.loads(line) for line in (directory/"events.jsonl").read_text(encoding="utf8").splitlines()]
    assert [e["step"] for e in events if e["event"]=="checkpoint_reused"] == ["llm.update_plan","jd.search_phones"]


def test_pause_requires_explicit_resume_cancel_is_terminal(tmp_path, monkeypatch):
    state, task, commits = isolated(monkeypatch, tmp_path)
    checkpoint = cp.Checkpoint(tmp_path/"jobs"/JOB, OWNER, task, BODY)
    checkpoint.initialize()

    async def scenario():
        waiting = asyncio.Event()
        async def work(*args, **kwargs):
            waiting.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(api,"run_turn",work)
        await api.current_snapshot(OWNER)
        await asyncio.wait_for(waiting.wait(), 2)
        worker = api._jobs[JOB]
        assert (await api.pause(JOB, OWNER, None))["status"] == "paused"
        await worker
        await asyncio.sleep(0)
        assert (await api.current_snapshot(OWNER))["status"] == "paused" and JOB not in api._jobs
        for key, code in [("other",404)]:
            with pytest.raises(HTTPException) as exc:
                await api.resume(JOB,key,None)
            assert exc.value.status_code == code
        waiting.clear()
        assert (await api.resume(JOB,OWNER,None))["status"] == "running"
        await asyncio.wait_for(waiting.wait(), 2)
        worker = api._jobs[JOB]
        assert (await api.cancel(OWNER,None))["status"] == "cancelled"
        await worker
        with pytest.raises(HTTPException) as exc:
            await api.resume(JOB,OWNER,None)
        assert exc.value.status_code == 409
        assert (await api.current_snapshot(OWNER))["status"] == "cancelled"
        assert not commits and JOB not in api._jobs
    asyncio.run(scenario())


def test_binding_revision_and_live_worker_exclusion(tmp_path, monkeypatch):
    state, task, commits = isolated(monkeypatch,tmp_path)
    directory = tmp_path/"jobs"/JOB
    cp.Checkpoint(directory,OWNER,task,BODY).initialize()
    assert not cp.Checkpoint(directory,"other",task,BODY).matches()
    with cp.claim(directory):
        assert cp.claim(directory) is None
        assert asyncio.run(api.current_snapshot(OWNER))["status"] == "running"
        assert JOB not in api._jobs
    task.revision += 1
    assert asyncio.run(api.current_snapshot(OWNER))["status"] == "failed"
    assert JOB not in api._jobs and not commits


def test_release_only_orphaned_exact_publication_lease(tmp_path):
    class Leases:
        value = "old"
        race = False
        async def get(self, key):
            return self.value
        async def eval(self, script, count, key, expected):
            assert script == api.ws._UNLOCK and key == OWNER+":lock" and count==1
            if self.race:
                self.value = "new"
            if self.value != expected:
                return 0
            self.value = None
            return 1

    db = Leases()
    cp.remember_publication(tmp_path, OWNER, db.value)
    async def release(owner=OWNER):
        return await cp.recover_publication(tmp_path,owner,db,api.ws._UNLOCK)
    with cp.claim(tmp_path):
        assert not asyncio.run(release())
    assert not asyncio.run(release("other"))
    db.race = True
    assert not asyncio.run(release()) and db.value == "new"
    db.race = False
    assert not asyncio.run(release()) and db.value == "new"
    db.value = "old"
    assert asyncio.run(release()) and db.value is None


def test_interrupted_read_never_confirms_or_poison_recovery(tmp_path):
    checkpoint = cp.Checkpoint(tmp_path, OWNER, task_fixture(), BODY)
    checkpoint.initialize()
    invoked = []
    async def attempt(first):
        invoked.append(first)
        if first:
            raise TimeoutError()
        return {"id":"jd:3"}
    async def scenario():
        with checkpoint.activate(), pytest.raises(TimeoutError):
            await cp.read_step("jd.get_phone", ["jd:3"], lambda:attempt(True))
        assert not list(tmp_path.glob("checkpoint-0*.json"))
        for _ in range(2):
            restored = cp.Checkpoint(tmp_path, OWNER, task_fixture(), BODY)
            with restored.activate():
                assert await cp.read_step("jd.get_phone", ["jd:3"], lambda:attempt(False)) == {"id":"jd:3"}
        assert invoked == [True,False]
    asyncio.run(scenario())
