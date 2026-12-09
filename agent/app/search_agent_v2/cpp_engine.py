"""Private, worker-owned llama.cpp server. No independent public model endpoint."""
from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import httpx

from .assets import QWEN, REPO
from .ann import FAST_DATA
from .context_window import INPUT_LIMIT, WINDOW


class CppEngine:
    def __init__(self, cancel):
        self.cancel = cancel
        self.process = self.log = self.client = self.tokenizer = None
        self.job = None
        self.key = secrets.token_urlsafe(32)
        self.starts = 0
        self.planning_lora = os.environ.get('SEARCH_AGENT_V2_PLANNING_LORA')
        atexit.register(self.close)

    def close(self):
        if self.client:
            self.client.close(); self.client = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(5)
            except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()
        self.process = None
        if self.log: self.log.close(); self.log = None
        if self.job:
            import ctypes
            from ctypes import wintypes
            close=ctypes.windll.kernel32.CloseHandle
            close.argtypes=[wintypes.HANDLE]
            close(self.job); self.job = None

    def _own_child(self):
        if os.name != 'nt': return
        # Closing the worker also closes this handle and kills its model child,
        # including an unexpected worker exit while it owns the GPU lease.
        import ctypes
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_ = [('a',ctypes.c_int64),('b',ctypes.c_int64),('flags',wintypes.DWORD),
                        ('min',ctypes.c_size_t),('max',ctypes.c_size_t),('active',wintypes.DWORD),
                        ('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
        class Limits(ctypes.Structure):
            _fields_ = [('basic',Basic),('io',ctypes.c_uint64*6),('process',ctypes.c_size_t),
                        ('job',ctypes.c_size_t),('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateJobObjectW.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        kernel.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
        handle=kernel.CreateJobObjectW(None,None)
        limits=Limits(); limits.basic.flags=0x2000
        if not handle or not kernel.SetInformationJobObject(handle,9,ctypes.byref(limits),ctypes.sizeof(limits)) or not kernel.AssignProcessToJobObject(handle,int(self.process._handle)):
            if handle:kernel.CloseHandle(handle)
            self.close()
            raise OSError(ctypes.get_last_error(),'Cannot establish private model process ownership')
        self.job=handle

    def start(self):
        if self.process and self.process.poll() is None: return False
        self.close()
        root=Path(os.environ.get('SEARCH_AGENT_V2_CPP_HOME','D:/agent-datasets/search-agent-overnight-20261110/engines/llama-cpp/bin'))
        model=Path(os.environ.get('SEARCH_AGENT_V2_GGUF','D:/agent-datasets/search-agent-overnight-20261110/models/qwen3-4b-instruct-2507-q4_k_m.gguf'))
        if not (root/'llama-server.exe').is_file() or not model.is_file():
            raise RuntimeError('Prepared llama.cpp binary/model missing; run preparation or select transformers')
        FAST_DATA.mkdir(parents=True,exist_ok=True)
        keyfile=FAST_DATA/f'cpp-{os.getpid()}.key'
        keyfile.write_text(self.key,encoding='ascii')
        port=int(os.environ.get('SEARCH_AGENT_V2_CPP_PORT','18471'))
        env=dict(os.environ)
        cuda=Path(os.environ.get('SEARCH_AGENT_V2_CUDA_DLL',str(Path(os.__file__).parents[0]/'site-packages/torch/lib')))
        # The Python runtime can be reached through a preserved Windows junction.
        if not (cuda/'cudart64_12.dll').exists():
            import torch
            cuda=Path(torch.__file__).parent/'lib'
        env['PATH']=str(cuda)+os.pathsep+env['PATH']
        api_port = json.loads((REPO / 'config/local-app.json').read_text(encoding='utf-8'))['apiPort']
        command=[str(root/'llama-server.exe'),'-m',str(model),'-ngl','99','-c',str(WINDOW),'-np','1',
                 '-fa','on','-ctk','q8_0','-ctv','q8_0','--host','127.0.0.1','--port',str(port),
                 '--no-webui','--cors-origins',f'http://127.0.0.1:{api_port}','--api-key-file',str(keyfile),'-t','4']
        if self.planning_lora:
            command.extend(['--lora', self.planning_lora, '--lora-init-without-apply'])
        self.log=(FAST_DATA/'llama-server.log').open('ab')
        self.process=subprocess.Popen(command,env=env,stdout=self.log,stderr=self.log,
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self._own_child()
        self.client=httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,
            headers={'Authorization':f'Bearer {self.key}'},timeout=httpx.Timeout(180,connect=2))
        try:
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                if self.cancel.is_set(): raise InterruptedError('Model loading cancelled')
                if self.process.poll() is not None:raise RuntimeError('Private llama.cpp exited; inspect llama-server.log')
                try:
                    if self.client.get('/health',timeout=1).status_code==200:break
                except httpx.HTTPError:pass
                time.sleep(.1)
            else:raise TimeoutError('Private llama.cpp readiness timed out')
        except BaseException:
            self.close();raise
        finally:
            keyfile.unlink(missing_ok=True)
        self.starts+=1
        return True

    def generate(self, request, on_draft=None):
        from .prompts import messages, VERSION
        from .json_output import parse
        from .schemas import output_schema
        started=time.perf_counter()
        cold=self.start()
        ready=time.perf_counter()
        if self.tokenizer is None:
            from transformers import AutoTokenizer
            self.tokenizer=AutoTokenizer.from_pretrained(QWEN,local_files_only=True)
        prompt=self.tokenizer.apply_chat_template(messages(request['stage'],request['payload']),
                                                  tokenize=False,add_generation_prompt=True)
        tokens=self.tokenizer(prompt).input_ids
        if len(tokens)>INPUT_LIMIT:raise ValueError(f'Local prompt exceeds {INPUT_LIMIT} token budget')
        encoded=time.perf_counter();first=None;pieces=[];last={};sent_at=0
        last_draft = ""
        from .drafts import answer_draft
        use_lora = bool(self.planning_lora) and request['stage'] == 'update_plan'
        adapters = [{'id': 0, 'scale': 1.0}] if use_lora else []
        with self.client.stream('POST','/completion',json={'prompt':tokens,'temperature':0,'n_predict':768,
                'stream':True,'cache_prompt':True,'lora':adapters,'json_schema':output_schema(request['stage'],request['payload'])}) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if self.cancel.is_set():raise InterruptedError('Owned model phase cancelled')
                if not line.startswith('data: '):continue
                obj=json.loads(line[6:]);last=obj
                if obj.get('content'):
                    if first is None:first=time.perf_counter()
                    pieces.append(obj['content'])
                    if on_draft and time.perf_counter()-sent_at>=.05:
                        draft=answer_draft(''.join(pieces))
                        if draft and draft != last_draft:
                            on_draft(draft)
                            last_draft = draft
                            sent_at = time.perf_counter()
        raw=''.join(pieces)
        if on_draft:
            draft = answer_draft(raw)
            if draft and draft != last_draft:
                on_draft(draft)
        value,error,normalization=parse(raw,request['stage'])
        timing=last.get('timings',{})
        return {'results':[{'output':value,'raw':raw,'parse_error':error,'normalization':normalization,
            'input_tokens':len(tokens),'generated_tokens':timing.get('predicted_n'),
            'generated_tokens_include_eos':True,'timing':{
                'model_was_cached':not cold,'model_ready_seconds':ready-started,
                'prompt_encode_seconds':encoded-ready,'first_token_seconds':None if first is None else first-encoded,
                'generate_seconds':time.perf_counter()-encoded,
                'decode_seconds':timing.get('predicted_ms',0)/1000,
                'decode_tokens_per_second':timing.get('predicted_per_second'),
                'prompt_cached_tokens':timing.get('cache_n',0)}}],
            'model':str(QWEN),'quantization':'Q4_K_M','engine':'llama.cpp-b12110',
            'prompt_version':VERSION,'model_server_pid':self.process.pid,
            'planning_lora':self.planning_lora if use_lora else None}
