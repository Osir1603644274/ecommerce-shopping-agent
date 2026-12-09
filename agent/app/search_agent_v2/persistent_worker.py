"""One long-lived GPU owner, reusable models and memory-aware device placement."""
from __future__ import annotations
import gc
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

from .assets import SITE, QWEN, COLBERT, CE, SAVED, REPLICA, dump, device_lease

VERSION = "v2-persistent-ann-20261111.15"


class Engine:
    def __init__(self):
        sys.path.insert(0, str(SITE))
        import torch
        self.torch = torch
        torch.set_num_threads(4)
        self.models, self.loads, self.last_used = {}, {}, {}
        self.initial_sources = {}
        self.lexical = self.ann = None
        self.cancel = threading.Event()
        self.qtokenizer = self.dtokenizer = self.ctokenizer = None
        self.din_cache = None
        self.low_latency = os.environ.get("SEARCH_AGENT_V2_LOW_LATENCY") == "true"
        self.cpp = None
        self.on_draft = None
        self.on_recall_stage = None
        from .tool_cache import FrozenToolCache
        self.tool_cache=FrozenToolCache()
        from .model_parking import ModelParking
        self.parking=ModelParking()

    def module(self, name):
        value = self.models[name]
        return value.model if name == "colbert" else value

    def room(self, required, keep=()):
        torch = self.torch
        torch.cuda.empty_cache()
        for name in sorted(self.models, key=lambda n:self.last_used.get(n, 0)):
            if torch.cuda.mem_get_info()[0] >= required: break
            if name in keep or name == "qwen": continue
            module = self.module(name)
            if next(module.parameters()).device.type == "cuda":
                self.parking.park(name,module,torch); gc.collect(); torch.cuda.empty_cache()
        if torch.cuda.mem_get_info()[0] < required:
            raise MemoryError("GPU headroom insufficient after parking idle retrieval models")

    def loaded(self, name, value, source="checkpoint"):
        self.models[name] = value
        self.loads[name] = self.loads.get(name, 0)+1
        self.last_used[name] = time.monotonic()
        self.initial_sources[name] = source
        return value

    def activate(self, name, reserve):
        model = self.module(name)
        weight = sum(p.numel()*p.element_size() for p in model.parameters()) if next(model.parameters()).device.type != "cuda" else 0
        self.room(weight+reserve, (name,))
        model.to("cuda"); model.eval()
        self.last_used[name] = time.monotonic()
        return self.models[name]

    def check(self):
        if self.cancel.is_set(): raise InterruptedError("Owned model phase cancelled")

    def qwen(self):
        if "qwen" not in self.models:
            from transformers import AutoTokenizer, AutoModelForCausalLM, BitsAndBytesConfig
            self.room(3600*1024**2)
            self.qtokenizer = AutoTokenizer.from_pretrained(QWEN, local_files_only=True)
            quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                                      bnb_4bit_compute_dtype=self.torch.bfloat16)
            model = AutoModelForCausalLM.from_pretrained(QWEN, local_files_only=True, torch_dtype=self.torch.bfloat16,
                quantization_config=quant, device_map={"":0}, low_cpu_mem_usage=True, attn_implementation="sdpa")
            model.eval(); model.requires_grad_(False)
            self.loaded("qwen", model)
        elif next(self.models['qwen'].parameters()).device.type!='cuda':
            self.room(3600*1024**2,('qwen',))
            self.models['qwen'].to('cuda')
            self.last_used['qwen']=time.monotonic()
        return self.models["qwen"]

    def llm(self, request):
        if os.environ.get('SEARCH_AGENT_V2_LLM_ENGINE','transformers') == 'llama.cpp':
            from .cpp_engine import CppEngine
            if self.cpp is None:self.cpp=CppEngine(self.cancel)
            result=self.cpp.generate(request,self.on_draft)
            self.loads['qwen']=self.cpp.starts
            self.initial_sources['qwen']='GGUF-Q4_K_M'
            return result
        from transformers import StoppingCriteria, StoppingCriteriaList
        from .prompts import messages, VERSION as prompt_version
        from .telemetry import GenerationTiming
        started = time.perf_counter()
        cached = "qwen" in self.models
        model = self.qwen(); self.check()
        model_ready = time.perf_counter()
        prompt = self.qtokenizer.apply_chat_template(messages(request["stage"], request["payload"]), tokenize=False, add_generation_prompt=True)
        tokens = self.qtokenizer(prompt, return_tensors="pt")
        count = tokens.input_ids.shape[1]
        from .context_window import INPUT_LIMIT
        if count > INPUT_LIMIT: raise ValueError(f"Local prompt exceeds {INPUT_LIMIT} token budget")
        encoded = time.perf_counter()
        self.room(int((600+.15*(count+768))*1024**2), ("qwen",))
        tokens = tokens.to("cuda")
        self.torch.cuda.synchronize()
        prepared = time.perf_counter()
        event = self.cancel
        torch = self.torch
        timing = GenerationTiming()
        class Cancel(StoppingCriteria):
            def __call__(self, input_ids, scores, **kwargs):
                if timing.first is None:
                    torch.cuda.synchronize()
                    timing.first_token()
                return event.is_set()
        with self.torch.inference_mode():
            output = model.generate(**tokens, do_sample=False, max_new_tokens=768,
                pad_token_id=self.qtokenizer.eos_token_id, eos_token_id=self.qtokenizer.eos_token_id,
                stopping_criteria=StoppingCriteriaList([Cancel()]))
        self.torch.cuda.synchronize()
        generated_tokens = output.shape[1] - count
        breakdown = timing.finish(generated_tokens)
        self.check()
        post_started = time.perf_counter()
        raw = self.qtokenizer.decode(output[0,count:], skip_special_tokens=True)
        from .json_output import parse
        value,error,normalization=parse(raw,request['stage'])
        del tokens, output
        breakdown.update(model_was_cached=cached, model_ready_seconds=model_ready-started,
                         prompt_encode_seconds=encoded-model_ready, gpu_prepare_seconds=prepared-encoded,
                         postprocess_seconds=time.perf_counter()-post_started)
        return {"results":[{"output":value,"raw":raw,"parse_error":error,"normalization":normalization,
                            "input_tokens":count,"generated_tokens":generated_tokens,
                            "generated_tokens_include_eos":True,"timing":breakdown}],
                "model":str(QWEN),"quantization":"NF4","prompt_version":prompt_version}

    def dpr(self, queries):
        from transformers import AutoConfig, AutoModel, BertModel, BertTokenizer
        if "dpr" not in self.models:
            self.room(800*1024**2)
            path = SAVED/"upstream/runs/dpr-v1/best/query_encoder"
            self.dtokenizer = BertTokenizer.from_pretrained(path, local_files_only=True)
            # Preserve the trained tower's FP32 forward and final FP16 CLS cast.
            if self.parking.available('dpr'):
                with self.torch.device('meta'):
                    model=AutoModel.from_config(AutoConfig.from_pretrained(path,local_files_only=True),
                        add_pooling_layer=False,torch_dtype=self.torch.float32,attn_implementation='sdpa')
                self.parking.restore('dpr',model,self.torch)
                self.loaded('dpr',model.to('cuda').eval(),'prepared_parking_cache')
            else:
                self.loaded("dpr", BertModel.from_pretrained(path, local_files_only=True, add_pooling_layer=False,low_cpu_mem_usage=True,device_map={'':0}).eval())
        model = self.activate("dpr", 180*1024**2)
        results = []
        with self.torch.inference_mode():
            for query in queries:
                self.check()
                token = self.dtokenizer([query.replace('’', "'")], max_length=64, padding="max_length", truncation=True, return_tensors="pt").to("cuda")
                results.append(model(**token).last_hidden_state[0,0,:].to(self.torch.float16))
        return results

    def recall(self, request):
        from .ann import Lexical, ANN
        stage = self.on_recall_stage
        index_at = time.perf_counter()
        if stage: stage("index_ready")
        if self.lexical is None: self.lexical = Lexical()
        if self.ann is None: self.ann = ANN()
        index_seconds = time.perf_counter()-index_at
        if stage and not request.get("dense_only"): stage("bm25")
        lexical_at = time.perf_counter()
        lexical = [] if request.get("dense_only") else self.lexical.search(request["query"], self.cancel)
        encode_at = time.perf_counter()
        if stage: stage("encode")
        query = self.dpr([request["query"]])[0]
        self.torch.cuda.current_stream().synchronize()
        encode_seconds = time.perf_counter() - encode_at
        ids, timing = self.ann.search(query, self.torch, check=self.check, stage=stage)
        mapping_at = time.perf_counter()
        if stage: stage("mapping")
        dense = self.lexical.docids(ids)
        timing["mapping_seconds"] = time.perf_counter() - mapping_at
        timing["index_ready_seconds"] = index_seconds
        if stage: stage(None)
        if not request.get("dense_only"):
            timing["bm25_seconds"] = encode_at - lexical_at
        timing["encode_seconds"] = encode_seconds
        return {"routes":{"bm25":lexical,"dpr":dense},"identity":{
            "runtime":VERSION,"cached_candidates":False,"vector_metric":"inner_product", "ann":timing,
            "lexical_index_sha256":self.lexical.meta["index_sha256"],"online_full_hashes":False}}

    def colbert(self, request):
        if "colbert" not in self.models:
            from .colbert_cache import load
            self.room(1600*1024**2)
            model=load(self.torch,self.parking)
            self.loaded("colbert",model,model.initialization)
        model = self.activate("colbert", 300*1024**2)
        scores = model.score(request["query"], [p["title"] for p in request["products"]], self.check)
        return {"scores":scores,"model":str(COLBERT),
                "initialization":model.initialization}

    def ce(self, request):
        if "ce" not in self.models:
            from transformers import AutoConfig, AutoTokenizer, AutoModelForSequenceClassification
            self.room(900*1024**2)
            self.ctokenizer = AutoTokenizer.from_pretrained(CE, local_files_only=True)
            from .ann import FAST_DATA
            if self.parking.available('ce'):
                with self.torch.device('meta'):
                    base=AutoModelForSequenceClassification.from_config(
                        AutoConfig.from_pretrained(FAST_DATA/'ce-base-fp16',local_files_only=True),
                        torch_dtype=self.torch.float16,attn_implementation='sdpa')
                self.parking.restore('ce',base,self.torch)
                self.loaded('ce',base.to('cuda').eval(),'prepared_parking_cache')
            else:
                from peft import PeftModel
                base = AutoModelForSequenceClassification.from_pretrained(FAST_DATA/'ce-base-fp16', local_files_only=True,
                    torch_dtype=self.torch.float16,low_cpu_mem_usage=True,device_map={'':0})
                self.loaded("ce", PeftModel.from_pretrained(base, CE, local_files_only=True).merge_and_unload().eval())
        model = self.activate("ce", 240*1024**2)
        pairs = [[request["query"]," ".join([p["title"],p["brand"],*p["categories"]])] for p in request["products"]]
        result = []
        batch_size = 16 if self.low_latency else 8
        with self.torch.inference_mode():
            for start in range(0,len(pairs),batch_size):
                self.check()
                tokens = self.ctokenizer(pairs[start:start+batch_size],padding=True,truncation=True,max_length=256,return_tensors="pt").to("cuda")
                scores=model(**tokens).logits.view(-1).float()
                if not self.torch.isfinite(scores).all():raise ValueError("Non-finite cross-encoder scores")
                result.extend(scores.cpu().tolist())
        return {"scores":result,"model":str(CE),"method":"pairwise-LoRA"}

    def run(self, request):
        started = time.perf_counter(); self.check()
        tool = request.get("tool")
        result=self.tool_cache.get(request)
        cache_hit=result is not None
        score_slots, reused_scores = [], 0
        if request.get("reuse_scores") and not cache_hit and tool in ("colbert", "ce"):
            score_slots, metadata = self.tool_cache.score_subset(request)
            reused_scores = sum(score is not None for score in score_slots)
            if score_slots and reused_scores == len(score_slots):
                result = {**metadata, "scores": score_slots}
                cache_hit = True
        park_qwen_at=time.perf_counter()
        if not cache_hit and request.get('tool') in ('recall','encode_queries','colbert','ce') and 'qwen' in self.models:
            model=self.models['qwen']
            if next(model.parameters()).device.type=='cuda':
                self.parking.park('qwen',model,self.torch)
                gc.collect();self.torch.cuda.empty_cache()
        qwen_parking_seconds=time.perf_counter()-park_qwen_at
        if cache_hit:pass
        elif "stage" in request: result = self.llm(request)
        elif request["tool"] == "encode_queries":
            result = {"vectors":[v.float().cpu().tolist() for v in self.dpr(request["queries"])]}
        elif request["tool"] == "din":
            from .din_cache import DINCache
            if self.din_cache is None:
                self.din_cache=DINCache();self.loads["din"]=1
            result = self.din_cache.score(request)
        else:
            scorer = {"recall":self.recall,"colbert":self.colbert,"ce":self.ce}[tool]
            if reused_scores:
                missing = [product for product, score in zip(request["products"], score_slots) if score is None]
                result = scorer({**request, "products": missing})
                if len(result["scores"]) != len(missing):
                    raise ValueError("Partial scores mismatch")
                computed = iter(result["scores"])
                result["scores"] = [next(computed) if score is None else score for score in score_slots]
            else:
                result = scorer(request)
        if self.tool_cache.key(request) is not None:
            if not cache_hit:self.tool_cache.put(request,result)
            result['cache']={'hit':cache_hit,'scope':'frozen_model_scores','capacity':self.tool_cache.capacity}
            if tool in ("colbert", "ce"):
                result["cache"]["reused_scores"] = len(request["products"]) if cache_hit else reused_scores
        synchronize_at = time.perf_counter()
        self.check(); self.torch.cuda.synchronize()
        synchronize_seconds = time.perf_counter()-synchronize_at
        # Keep the two small retrieval models resident when ColBERT is out of
        # the serving path and there is enough room for Qwen and future batches.
        parked={'recall':'dpr','encode_queries':'dpr','colbert':'colbert','ce':'ce'}.get(request.get('tool'))
        parking_at = time.perf_counter()
        keep_resident = bool(parked in ('dpr', 'ce') and self.low_latency and self.cpp is not None
                             and self.torch.cuda.mem_get_info()[0] >= 1100 * 1024**2)
        if parked and not cache_hit and not keep_resident:
            self.parking.park(parked,self.module(parked),self.torch)
            # Replacing the device tensors releases the old storages by reference count.
            gc.collect(0) if self.low_latency else gc.collect()
            self.torch.cuda.empty_cache()
        import psutil
        memory=psutil.Process().memory_info()
        result.update(seconds=time.perf_counter()-started, runtime_version=VERSION, worker_pid=os.getpid(),
            model_load_counts=dict(self.loads),model_initialization_sources=dict(self.initial_sources),
            gpu_allocated_mib=self.torch.cuda.memory_allocated()/1024**2,
            worker_private_mib=getattr(memory,'private',memory.rss)/1024**2,
            maintenance_timing={"qwen_parking_seconds":qwen_parking_seconds,
                "synchronize_seconds":synchronize_seconds,"parking_seconds":time.perf_counter()-parking_at,
                "retrieval_resident":keep_resident})
        self.torch.cuda.empty_cache()
        return result


def main():
    protocol = sys.stdout
    sys.stdout = sys.stderr  # Model libraries cannot contaminate the JSONL pipe.
    engine = None
    for line in sys.stdin:
        command = json.loads(line)
        if command.get("action") == "exit": break
        if engine is None: engine = Engine()
        engine.cancel.clear()
        def draft(value):
            protocol.write(json.dumps({'id':command['id'],'event':'draft','text':value})+'\n');protocol.flush()
        engine.on_draft=draft
        # Save interrupted work even when the caller has already stopped waiting.
        stages = []
        def boundary(step):
            now = time.perf_counter()
            if stages and "seconds" not in stages[-1]:
                stages[-1]["seconds"] = now-stages[-1].pop("start")
            if step:
                stages.append({"step":step, "start":now, "status":"complete"})
        engine.on_recall_stage = boundary
        cancel = Path(command["cancel"])
        done = threading.Event()
        def watch():
            import psutil
            parent = int(os.environ.get("SEARCH_AGENT_V2_PARENT_PID", "0"))
            while not done.wait(.1):
                if cancel.exists() or (parent and not psutil.pid_exists(parent)):
                    engine.cancel.set(); return
        monitor = threading.Thread(target=watch, daemon=True); monitor.start()
        try:
            result = engine.run(json.loads(Path(command["input"]).read_text(encoding="utf-8")))
            dump(Path(command["output"]), result)
            reply = {"id":command["id"],"ok":True}
        except BaseException as exc:
            if stages:
                if "start" in stages[-1]:
                    stages[-1]["status"] = "interrupted"
                    boundary(None)
                protocol.write(json.dumps({"id":command["id"],"event":"partial_recall","steps":stages})+"\n")
                protocol.flush()
            traceback.print_exc(file=sys.stderr)
            reply = {"id":command["id"],"ok":False,"error":f"{type(exc).__name__}: {str(exc)[:400]}"}
        finally:
            # Retrieval parking already collects when releasing GPU storage.
            # Avoid scanning every long-lived model object after each JSON reply.
            done.set(); monitor.join(timeout=1); gc.collect(0)
        protocol.write(json.dumps(reply)+"\n"); protocol.flush()


if __name__ == "__main__":
    with device_lease(): main()
