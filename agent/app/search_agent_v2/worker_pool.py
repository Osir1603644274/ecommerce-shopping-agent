"""Private stdio model worker; shared across jobs, owned by this BFF process."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from .assets import REPO
from .ann import FAST_DATA


class WorkerPool:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.process = self.log = None
        self.prewarm_status='on_demand'
        self.prewarm_phase=None
        self.model_loads={}

    async def start(self):
        if self.process and self.process.returncode is None: return
        FAST_DATA.mkdir(parents=True, exist_ok=True)
        temporary = FAST_DATA/"tmp"; temporary.mkdir(exist_ok=True)
        self.log = (FAST_DATA/"persistent-worker.log").open("ab")
        env = {**os.environ,"PYTHONUTF8":"1","HF_HUB_OFFLINE":"1","TRANSFORMERS_OFFLINE":"1",
               "OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"4","MKL_NUM_THREADS":"4","PYTHONFAULTHANDLER":"1",
               "SEARCH_AGENT_V2_PARENT_PID":str(os.getpid()),"TEMP":str(temporary),"TMP":str(temporary)}
        self.process = await asyncio.create_subprocess_exec(sys.executable,"-m","agent.app.search_agent_v2.persistent_worker",
            cwd=REPO,env=env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=self.log)

    async def kill(self):
        p = self.process
        if p and p.returncode is None:
            if os.name == "nt":
                await asyncio.to_thread(subprocess.run,["taskkill","/PID",str(p.pid),"/T","/F"],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
            else: p.kill()
            await p.wait()
        await self.close_pipes(p)
        self.process = None
        if self.log: self.log.close(); self.log = None

    async def close(self):
        async with self.lock:
            p = self.process
            if p and p.returncode is None:
                try:
                    p.stdin.write(b'{"action":"exit"}\n'); await p.stdin.drain()
                except (BrokenPipeError,ConnectionResetError):pass
                try: await asyncio.wait_for(p.wait(), 8)
                except asyncio.TimeoutError: await self.kill()
            await self.close_pipes(p)
            if self.log: self.log.close(); self.log = None
            self.process = None

    @staticmethod
    async def close_pipes(process):
        if process is None:return
        if process.stdin:
            process.stdin.close()
            try:await process.stdin.wait_closed()
            except (BrokenPipeError,ConnectionResetError):pass
        # asyncio exposes no Process.close(); close the finished transport while
        # its Windows proactor loop is still alive, including unread EOF pipes.
        transport=getattr(process,'_transport',None)
        if transport is not None:transport.close()
        await asyncio.sleep(0)

    async def run(self, input_file: Path, output_file: Path, timeout=900, on_event=None):
        async with self.lock:
            await self.start()
            ident = secrets.token_hex(12)
            cancel = output_file.with_suffix(".cancel")
            cancel.unlink(missing_ok=True)
            command = dict(id=ident,input=str(input_file),output=str(output_file),cancel=str(cancel))
            self.process.stdin.write((json.dumps(command)+"\n").encode())
            async def read_reply():
                while True:
                    raw=await self.process.stdout.readline()
                    if not raw:
                        code=await self.process.wait()
                        raise RuntimeError(f'Persistent model worker exited ({code}); see persistent-worker.log')
                    reply=json.loads(raw)
                    if reply.get('id')!=ident:raise RuntimeError('Worker protocol response mismatch')
                    if reply.get('event')=='draft':
                        if on_event:await on_event({'status':'draft','text':reply.get('text','')})
                        continue
                    if reply.get('event')=='partial_recall':
                        if on_event: await on_event({'partial_recall':reply["steps"]})
                        continue
                    return reply
            reply_task = asyncio.create_task(read_reply())
            try:
                await self.process.stdin.drain()
                reply = await asyncio.wait_for(asyncio.shield(reply_task), timeout)
                if reply.get("id") != ident: raise RuntimeError("Worker protocol response mismatch")
                if not reply.get("ok"): raise RuntimeError(reply.get("error", "Model phase failed"))
                result=json.loads(output_file.read_text(encoding="utf-8"))
                self.model_loads=result.get('model_load_counts',{})
                return result
            except (asyncio.CancelledError, asyncio.TimeoutError):
                cancel.write_text("cancel",encoding="ascii")
                try: await asyncio.wait_for(asyncio.shield(reply_task), 30)
                except BaseException: await self.kill()
                raise
            except Exception:
                if not reply_task.done(): reply_task.cancel()
                if self.process and self.process.returncode is not None: await self.kill()
                raise


_pool = None
def get_pool():
    global _pool
    if _pool is None: _pool = WorkerPool()
    return _pool
