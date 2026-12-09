"""Standalone local integration. Two fresh Python processes share one disposable Redis.
Run this file directly from the project root with the project Python interpreter.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def process(mode, folder):
    import httpx
    from fastapi import FastAPI
    from agent.app.api import search_agent_v2 as api
    from agent.app.search_agent_v2 import checkpoint as cp, runtime
    from agent.app.settings import settings

    assert settings.redis_url == os.environ["REDIS_URL"]
    assert Path(settings.web_query_intake_path).parent == folder
    api.DATA = folder
    server = FastAPI()
    server.include_router(api.router)
    visitor = os.environ["GUIDE_TEST_VISITOR"]
    csrf = os.environ["GUIDE_TEST_CSRF"]
    path = "/api/commerce-demo/search-agent-v2"
    fault = os.environ["GUIDE_TEST_FAULT"]
    async def fixture(self, kind, request):
        assert mode == "first" and request["stage"] == "update_plan"
        self.sequence += 1
        output = {"update":{"query":"华为手机", "changes":[
            {"field":"brand", "value":{"include":["华为"]}, "source_text":"华为"},
            {"field":"budget", "value":{"max_cents":300000}, "source_text":"3000元以内"}]},
            "decision":{"action":"search", "tool":"jd.search_phones", "title_keyword":""}}
        return {"results":[{"output":output}]}
    runtime.LocalPhases.run = fixture

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://127.0.0.1",
            cookies={api.ws.VISITOR_COOKIE: visitor},
            headers={"origin":"http://127.0.0.1", "X-CSRF-Token":csrf}) as client:
        if mode == "first":
            prefix = "commerce:workspace:" + settings.commerce_workspace_epoch + ":"
            parent = prefix + api.ws.auth._digest(visitor) + ":guest"
            async with api.ws._lock(parent):
                await api.ws._save(parent, {**api.ws._fresh(), "csrf":csrf})
            record = cp.record_event
            def die(path,event,**details):
                record(path,event,**details)
                if event == "checkpoint_saved" and details["step"] == fault:
                    os._exit(71)
            cp.record_event = die
            if fault == "before_publication":
                async def die_after_commit(key, state):
                    task = await api.get_task_state(state["taskId"])
                    assert task.domain_state["searchAgentV2LastResult"]["jobId"] == state["jobId"]
                    os._exit(71)
                api.publish = die_after_commit
            received = await client.post(path+"/turn",json={
                "request_id":"test-recovery-request", "message":"在京东找3000元以内的华为手机"})
            received.raise_for_status()
            first = received.json()
            (folder/"accepted.json").write_text(json.dumps(
                {"jobId":first["jobId"],"taskId":first["taskId"],"status":first["status"]}),encoding="utf8")
            await api._jobs[first["jobId"]]
            raise RuntimeError("fault did not fire")
        async def unexpected(*args,**kwargs):
            raise AssertionError("completed tool was repeated")
        if fault != "llm.update_plan":
            runtime.jd_phones.execute = unexpected
        accepted = json.loads((folder/"accepted.json").read_bytes())
        job = accepted["jobId"]
        started = time.monotonic()
        conflicts = 0
        for _ in range(400):
            state = await client.get(path+"/state",params={"wait_job":job})
            if state.status_code == 409 and fault == "before_publication":
                # A hard exit during publication leaves the real Redis lease held until TTL.
                conflicts += 1
                await asyncio.sleep(.6)
                continue
            state.raise_for_status()
            snapshot = state.json()
            if snapshot["status"] != "running":
                break
            await asyncio.sleep(.02)
        assert snapshot["status"]=="completed",snapshot.get("error")
        assert snapshot["jobId"]==job and snapshot["taskId"]==accepted["taskId"]
        task = await api.get_task_state(snapshot["taskId"])
        assert task.revision == 2 and task.domain_state["searchAgentV2LastResult"]["jobId"] == job
        result = snapshot["result"]
        cards = result["products"]
        directory = folder/"jobs"/job
        confirmed = json.loads((directory/"checkpoint-002.json").read_bytes())["result"]["rows"]
        assert cards and [p["id"] for p in cards] == [p["id"] for p in confirmed]
        events = [json.loads(line) for line in (directory/"events.jsonl").read_text(encoding="utf8").splitlines()]
        restored = [e["step"] for e in events if e["event"]=="checkpoint_reused"]
        expected = {"llm.update_plan":["llm.update_plan"], "jd.search_phones":["llm.update_plan","jd.search_phones"],
                    "before_publication":[]}
        assert restored == expected[fault]
        assert len(list(directory.glob("jd-mcp-*.json"))) == 1
        report = dict(scope="ASGI guest requests, isolated Redis, fixed model output, real Go MCP",
                      injection=fault, lockConflicts=conflicts, **accepted,
                      finalStatus=snapshot["status"], taskRevision=task.revision, restored=restored,
                      cards=len(cards), sameOrder=True, toolCount=result["tool_calls"],
                      firstStateToCompletedMs=round((time.monotonic()-started)*1000,2))
        (folder/"verified.json").write_text(json.dumps(report,indent=2),encoding="utf8")
        print(json.dumps(report))


def run():
    import redis
    binary = shutil.which("redis-server")
    assert binary
    folder = Path(tempfile.mkdtemp(prefix="guide-crash-"))
    print(folder,flush=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    env = dict(os.environ, REDIS_URL=f"redis://127.0.0.1:{port}/0", COMMERCE_DEMO_ENABLED="true",
               SEARCH_AGENT_V2_MERGE_CALLS="true", COMMERCE_WORKSPACE_EPOCH=secrets.token_hex(12),
               WEB_QUERY_INTAKE_PATH=str(folder/"intake.db"),
               GUIDE_TEST_VISITOR=secrets.token_urlsafe(32), GUIDE_TEST_CSRF=secrets.token_urlsafe(32))
    with (folder/"redis.log").open("wb") as log:
        daemon = subprocess.Popen([binary,"--port",str(port),"--bind","127.0.0.1","--save","","--appendonly","no"],
                                  cwd=folder,stdout=log,stderr=subprocess.STDOUT)
        try:
            db = redis.Redis(host="127.0.0.1",port=port,socket_connect_timeout=.2)
            for _ in range(40):
                if daemon.poll() is not None:
                    raise RuntimeError("Redis failed to start")
                try:
                    if db.ping():
                        break
                except (redis.ConnectionError, redis.TimeoutError):
                    time.sleep(.1)
            assert db.info("server")["process_id"] == daemon.pid and db.dbsize()==0
            results = []
            for fault in ("llm.update_plan", "jd.search_phones", "before_publication"):
                case = folder/fault
                case.mkdir()
                env.update(GUIDE_TEST_FAULT=fault, COMMERCE_WORKSPACE_EPOCH=secrets.token_hex(12),
                           WEB_QUERY_INTAKE_PATH=str(case/"intake.db"))
                for mode, expected in (("first",71),("second",0)):
                    p = subprocess.run([sys.executable,"-X","utf8",__file__,mode,str(case)],
                                       cwd=ROOT,env=env,timeout=320 if fault=="before_publication" else 55)
                    assert p.returncode == expected, (mode,p.returncode)
                results.append(json.loads((case/"verified.json").read_bytes()))
                (folder/"results.json").write_text(json.dumps(results,indent=2),encoding="utf8")
        finally:
            if daemon.poll() is None:
                daemon.terminate()
                daemon.wait(timeout=10)


if __name__ == "__main__":
    if len(sys.argv)==1:
        run()
    else:
        asyncio.run(process(sys.argv[1], Path(sys.argv[2])))
