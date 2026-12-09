"""Model execution, GPU serialization, bounded recall and quote batches."""
from __future__ import annotations
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable
from .assets import REPO, dump
from .commerce import enrich, enabled as commerce_enabled, unavailable
from .latency import MODEL_WORKER_TIMEOUT_SECONDS, RECALL_TIMEOUT_SECONDS, OperationTimeout, bm25, cancel_pending, run_with_timeout
from .telemetry import record_event, save_record, retrieval_timer, worker_steps

GPU_QUEUE = asyncio.Lock()

class LocalPhases:
    def __init__(self, directory: Path, progress: Callable[[dict], Awaitable[None]]):
        self.directory, self.progress, self.sequence = directory, progress, 0
        self.timings = []
        self.fast_retrieval = False
        self.limited = set()

    async def run(self, kind: str, payload: dict):
        self.sequence += 1
        name = f"{self.sequence:02d}-{payload.get('stage') or payload.get('tool')}"
        if kind == "llm":
            from .prompts import messages, VERSION
            save_record(self.directory/f"{name}.prompt.json", {
                "prompt_version":VERSION,"messages":messages(payload["stage"],payload["payload"])})
        started = time.perf_counter()
        status, error = "complete", None
        record_event(self.directory, "phase_started", phase=name, kind=kind)
        try:
            if kind == "tool" and payload.get("tool") in ("recall", "ce", "colbert", "din"):
                tool, query = payload["tool"], payload["query"]
                with retrieval_timer(self.directory, query, tool) as timing:
                    result = await self._execute(kind, payload, name)
                    if (result.get("cache") or {}).get("hit"):
                        timing["status"] = "cached"
                    elif (result.get("cache") or {}).get("reused_scores"):
                        timing["status"] = "partial_cache"
                worker_steps(self.directory, query, tool, result)
                return result
            return await self._execute(kind, payload, name)
        except BaseException as exc:
            status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
            error = f"{type(exc).__name__}: {str(exc)[:1000]}"
            raise
        finally:
            timing = dict(phase=name, status=status, seconds=time.perf_counter()-started, error=error)
            self.timings.append(timing)
            record_event(self.directory, "phase_finished", **timing)

    async def _execute(self, kind: str, payload: dict, name: str):
        input_file, output_file = self.directory/f"{name}.input.json", self.directory/f"{name}.output.json"
        dump(input_file, payload)
        queue_at = time.perf_counter()
        if os.environ.get("SEARCH_AGENT_V2_RUNTIME") == "persistent":
            from .worker_pool import get_pool
            if get_pool().prewarm_status=='warming':await self.progress({'phase':'warmup','status':'running'})
            elif GPU_QUEUE.locked():await self.progress({'phase':'queue','status':'running'})
            async with GPU_QUEUE:
                queue_seconds = time.perf_counter()-queue_at
                await self.progress({'phase':name,'status':'running'})
                worker_at = time.perf_counter()
                async def draft(event):
                    if "partial_recall" in event:
                        for row in event["partial_recall"]:
                            record_event(self.directory, "retrieval_step", query=payload["query"], **row)
                    else:
                        await self.progress({'phase':name,**event})
                result = await get_pool().run(input_file, output_file,on_event=draft)
            result["orchestration_timing"] = {"queue_seconds":queue_seconds,
                "worker_wall_seconds":time.perf_counter()-worker_at}
            save_record(output_file, result)
            await self.progress({"phase":name,"status":"complete","seconds":result.get("seconds"),
                "queueSeconds":queue_seconds,"workerPid":result.get("worker_pid"),"modelLoads":result.get("model_load_counts")})
            return result
        module = "agent.app.search_agent_v2." + ("llm_worker" if kind == "llm" else "tool_worker")
        await self.progress({'phase':name,'status':'running'})
        temporary = self.directory / "tmp"
        temporary.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "TEMP":str(temporary), "TMP":str(temporary)}
        # Process boundary guarantees that Qwen and retrieval GPU allocations never overlap.
        async with GPU_QUEUE:
            queue_seconds = time.perf_counter()-queue_at
            worker_at = time.perf_counter()
            with (self.directory/f"{name}.log").open("wb") as log:
                process = await asyncio.create_subprocess_exec(sys.executable, "-m", module,
                    "--input", str(input_file), "--output", str(output_file), cwd=REPO,
                    env=env, stdout=log, stderr=asyncio.subprocess.STDOUT)
                try:
                    await asyncio.wait_for(process.wait(), timeout=900)
                except BaseException:
                    if process.returncode is None:
                        if os.name == "nt":
                            # The Windows venv redirector may own a second Python
                            # process. Killing only the wrapper leaks GPU work.
                            await asyncio.to_thread(subprocess.run,
                                ["taskkill","/PID",str(process.pid),"/T","/F"],
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
                        elif process.returncode is None:
                            process.kill()
                    await process.wait()
                    raise
            if process.returncode != 0:
                raise RuntimeError(f"本地模型阶段失败：{name}，详情保存在运行日志")
        result = json.loads(output_file.read_text(encoding="utf-8"))
        result["orchestration_timing"] = {"queue_seconds":queue_seconds,
            "worker_wall_seconds":time.perf_counter()-worker_at}
        save_record(output_file, result)
        await self.progress({"phase": name, "status": "complete", "seconds": result.get("seconds")})
        return result

    async def llm(self, stage: str, payload: dict, validate):
        from .context_window import prepare, WINDOW, INPUT_LIMIT
        for attempt in range(2):
            prepared = prepare(stage, payload)
            request = {"stage": stage, "payload": prepared}
            result = await run_with_timeout(lambda: self.run("llm", request), MODEL_WORKER_TIMEOUT_SECONDS)
            output = result["results"][0]["output"]
            row = result["results"][0]
            if row.get("input_tokens") is not None:
                self.context_usage = dict(stage=stage, input=row["input_tokens"],
                    output=row.get("generated_tokens"), window=WINDOW, input_limit=INPUT_LIMIT,
                    compressed_turns=(prepared.get("state", {}).get("history_summary") or {}).get("compressed_turns", 0))
            try:
                if output is None:raise ValueError(result['results'][0].get('parse_error') or 'Output must be a JSON object')
                validated = validate(output)
                save_record(self.directory/f"{self.sequence:02d}-{stage}.validation.json",
                            {"status":"accepted","attempt":attempt+1})
                record_event(self.directory, "model_validated", phase=f"{self.sequence:02d}-{stage}")
                return validated
            except (ValueError, TypeError, KeyError) as exc:
                await self.progress({'phase':stage,'status':'draft-clear'})
                save_record(self.directory/f"{self.sequence:02d}-{stage}.validation.json",
                            {"status":"rejected","attempt":attempt+1,"error":str(exc)[:1000]})
                record_event(self.directory,"validation_rejected",stage=stage,attempt=attempt+1,error=str(exc)[:1000])
                if attempt:
                    from .facts import UnsupportedFact,extractive_answer
                    if isinstance(exc,UnsupportedFact) and stage in ('plan','evaluate') and payload.get('evidence'):
                        fallback=extractive_answer(payload['evidence'])
                        validated=validate(fallback.model_dump())
                        record_event(self.directory,'extractive_fallback',stage=stage,reason=str(exc)[:1000])
                        return validated
                    raise ValueError("模型输出校验两次未通过，状态未提交") from exc
                payload = {**payload, "invalid_output": output if output is not None else result["results"][0]["raw"], "validation_error": str(exc)[:1000],
                           "repair_instruction": "按系统规定的JSON格式纠正上述错误，只输出正确对象。"}

    def limited_at(self, stage):
        self.limited.add(stage)
        record_event(self.directory, "time_budget_fallback", reason=stage)

    async def recall(self, query):
        request = {"tool": "recall", "query": query, "dense_only": True}
        lexical_query = " ".join([query, *(term for term in getattr(self,"account_terms",()) if term not in query)])
        async def lexical():
            with retrieval_timer(self.directory, query, "bm25") as timing:
                ids, seconds, hit = await bm25(lexical_query, with_cache_status=True)
                if hit:
                    timing["status"] = "cached"
                return ids, seconds
        tasks = {"bm25": asyncio.create_task(lexical())}
        phase = self.sequence + 1
        tasks["dpr"] = asyncio.create_task(self.run("tool", request))
        try:
            done, _ = await asyncio.wait(tasks.values(), timeout=RECALL_TIMEOUT_SECONDS)
            routes, identity = {"bm25": [], "dpr": []}, {}
            errors = []
            for name, task in tasks.items():
                if task not in done:
                    continue
                try:
                    result = task.result()
                    if name == "bm25":
                        routes["bm25"], identity["bm25_seconds"] = result
                    else:
                        routes["dpr"] = result["routes"]["dpr"]
                        identity.update(result["identity"])
                except Exception as exc:
                    errors.append(exc)
                    record_event(self.directory, "recall_route_failed", route=name, error=type(exc).__name__)
            if len(done) != 2 or errors:
                self.limited_at("recall")
                identity["partial_recall"] = True
                if not any(routes.values()):
                    if len(errors) == len(tasks):
                        raise errors[0]
                    raise OperationTimeout()
            # Keep this receipt separate from the worker's possibly late output.
            save_record(self.directory/f"{phase:02d}-recall.routes.json", routes)
            identity["bm25_query"] = lexical_query
            return {"routes": routes, "identity": identity}
        finally:
            cancel_pending(tasks.values())

    async def quote(self, products, *, timeout):
        from .quote_trace import QuoteBatch, current_batch
        if not products or not commerce_enabled():
            return products
        batches = [products[i:i+20] for i in range(0, len(products), 20)]
        async def fetch(batch, trace):
            token = current_batch.set(trace)
            try:
                rows = await enrich(batch)
                trace.mark("finished", purchasable=sum(bool((p.get("commerce") or {}).get("purchasable")) for p in rows))
                return rows
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                trace.mark("failed", lastStage=trace.stage, error=type(exc).__name__)
                raise
            finally:
                current_batch.reset(token)

        traces = [QuoteBatch(self.directory,len(batch)) for batch in batches]
        for trace in traces:
            trace.mark("queued")
        await self.progress({"phase": "quote", "status": "running"})
        tasks = [asyncio.create_task(fetch(batch, trace)) for batch, trace in zip(batches, traces)]
        try:
            done, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                self.limited_at("commerce_quote")
            rows = [p for batch, task in zip(batches, tasks)
                    for p in (task.result() if task in done else
                              [unavailable(p, "本轮未及时取得交易报价") for p in batch])]
            if any((p.get("commerce") or {}).get("reason") == "交易报价服务暂不可用" for p in rows):
                self.limited_at("commerce_service")
            return rows
        finally:
            for task, trace in zip(tasks, traces):
                if not task.done():
                    trace.mark("cancelled", lastStage=trace.stage)
            cancel_pending(tasks)

