"""Local-only owner isolation and real worker cancellation acceptance."""
import json
import time
import uuid

import httpx
import psutil

from .assets import DATA, REPO, dump


def main():
    port = json.loads((REPO / "config/local-app.json").read_text(encoding="utf-8"))["apiPort"]
    base = f"http://127.0.0.1:{port}"
    root=base+"/api/commerce-demo"
    with httpx.Client(timeout=20,headers={"Origin":base}) as client:
        boot=client.get(root+"/workspace");boot.raise_for_status()
        client.headers["X-CSRF-Token"]=boot.json()["csrfToken"]
        before=client.get(root+"/search-agent-v2/state").json()
        started=client.post(root+"/search-agent-v2/turn",json={"message":"你好","request_id":str(uuid.uuid4())})
        started.raise_for_status();job=started.json()["jobId"]
        print(json.dumps({"job":job,"phase":"waiting for owned worker"}),flush=True)
        deadline=time.monotonic()+600
        owned={}
        while time.monotonic()<deadline:
            for process in psutil.process_iter(["pid","cmdline","create_time"]):
                command=" ".join(process.info["cmdline"] or [])
                if job in command and "agent.app.search_agent_v2.llm_worker" in command:
                    owned[process.pid]=process.info["create_time"]
            if len(owned)>=2:break
            time.sleep(1)
        if not owned:
            client.post(root+"/search-agent-v2/cancel")
            raise RuntimeError("No real worker appeared within acceptance budget")
        # Wait for the worker to initialize CUDA rather than cancelling only a queued job.
        log=DATA/"jobs"/job/"01-update.log"
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            if log.exists() and "configuration_utils" in log.read_text(encoding="utf-8",errors="replace"):break
            state=client.get(root+"/search-agent-v2/state").json()
            if state["status"]!="running":raise RuntimeError("Acceptance task ended before active cancellation")
            time.sleep(1)
        cancelled=client.post(root+"/search-agent-v2/cancel");cancelled.raise_for_status()
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            alive=[]
            for pid,created in owned.items():
                try:
                    if psutil.Process(pid).create_time()==created:alive.append(pid)
                except psutil.NoSuchProcess:pass
            if not alive:break
            time.sleep(.5)
        state=client.get(root+"/search-agent-v2/state").json()
        assert not alive,alive
        assert state["status"]=="cancelled" and state.get("result")==before.get("result")
        assert not (DATA/"jobs"/job/"result.json").exists()
        report={"status":"passed","scope":"active worker tree cancellation","job_id":job,
                "state_unchanged":True,"owned_processes_gone":list(owned),"result_file_absent":True}
        dump(DATA/"api-active-cancel-check.json",report)
        print(json.dumps(report),flush=True)


if __name__=="__main__":main()
