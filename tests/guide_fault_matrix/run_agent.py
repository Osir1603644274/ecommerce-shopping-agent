"""Run from repository root with the repository Python. Only mocked I/O."""
from pathlib import Path
import argparse
import asyncio
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
fixture = runpy.run_path(str(REPO / "tests/test_search_agent_v2_recovery.py"))
runtime,api,cp,job,owner=[fixture[k] for k in ("runtime","api","cp","JOB","OWNER")]

def child(root, fault):
    original=cp.record_event
    def inject(path,event,**details):
        original(path,event,**details)
        if event=="checkpoint_entered" and details["step"]=="jd.search_phones" and fault=="before":
            os._exit(72)
    cp.record_event=inject
    if fault=="before_receipt":
        write=cp._write
        def stop(path,value):
            if path.name=="checkpoint-002.json":
                assert value["result"]["calls"]==1 and value["result"]["rows"]
                os._exit(73)
            write(path,value)
        cp._write=stop
    fixture["run_child"](root,False)

def run(root,fault):
    with pytest.MonkeyPatch.context() as patch:
        state,task,commits=fixture["isolated"](patch,root)
        tool_calls=[]
        async def disallow(*args,**kwargs):
            raise AssertionError("model called after confirmed plan")
        async def read(action,query,constraints,indices,directory,offset,on_dispatch,**kwargs):
            tool_calls.append(action.tool)
            on_dispatch()
            return [{"id":"jd:8","title":"华为手机","price_cents":219900,"price_source":"jd_phone_dataset"}]
        patch.setattr(runtime.LocalPhases,"run",disallow)
        patch.setattr(runtime.jd_phones,"execute",read)
        code=subprocess.run([sys.executable,"-X","utf8",__file__,"child",str(root),fault],timeout=45).returncode
        assert code=={"before":72,"before_receipt":73,"after":71}[fault]
        async def recover():
            started=time.perf_counter()
            await api.current_snapshot(owner)
            await api._jobs[job]
            return (time.perf_counter()-started)*1000
        ms=asyncio.run(recover())
        assert state["status"]=="completed" and len(commits)==1 and task.revision==2
        assert state["result"]["state"]["shown"]==["jd:8"]
        assert len(tool_calls)==int(fault!="after")
        return dict(fault=fault,exit=code,hit=True,eligible=True,status=state["status"],commits=len(commits),
                    additional_tool_calls=len(tool_calls),recovery_ms=round(ms,4))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path(tempfile.gettempdir()))
    destination = parser.parse_args().out_dir.resolve()
    if destination.is_relative_to(REPO):
        parser.error("Choose an output directory outside the repository.")
    destination.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="matrix-", dir=destination))
    rows=[run(root/f,f) for f in ("before","before_receipt","after")]
    for test,status in [("test_pause_requires_explicit_resume_cancel_is_terminal","cancelled"),
                        ("test_binding_revision_and_live_worker_exclusion","revision_mismatch")]:
        with pytest.MonkeyPatch.context() as patch:
            fixture[test](root/status,patch)
        rows.append(dict(fault=status,status=status,hit=True,eligible=False,commits=0))
    path=root/"agent-matrix.json"
    path.write_text(json.dumps(rows,indent=2),encoding="utf8")
    print(path)

if __name__=="__main__":
    if sys.argv[1:2]==["child"]: child(Path(sys.argv[2]),sys.argv[3])
    else: main()
