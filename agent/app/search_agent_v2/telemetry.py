"""Durable local interaction records; instrumentation never controls commerce."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time

from .assets import dump

log = logging.getLogger(__name__)
trace_changed = ContextVar("trace_changed", default=None)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def save_record(path: Path, value):
    try:
        dump(path, value)
    except (OSError, TypeError, ValueError):
        log.exception("Could not save local interaction record: %s", path)


def record_event(directory: Path | None, event: str, **details):
    if directory is None:
        return
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"at_utc": utc_now(), "event": event, **details}, ensure_ascii=False) + "\n")
        listener = trace_changed.get()
        if listener is not None and event not in ("retrieval_step", "quote_batch"):
            listener(directory)
    except (OSError, TypeError, ValueError):
        log.exception("Could not append local interaction event: %s", directory)


class InteractionLog:
    def __init__(self, directory: Path):
        self.directory = directory

    def update(self, **details):
        path = self.directory / "interaction.json"
        try:
            current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            current = {}
        current.update(schema_version=1, job_id=self.directory.name, **details)
        save_record(path, current)

    def start(self, **details):
        self.update(status="accepted", accepted_at_utc=utc_now(), **details)
        record_event(self.directory, "request_accepted")

    def finish(self, status: str, **details):
        self.update(status=status, finished_at_utc=utc_now(), **details)
        record_event(self.directory, "request_finished", status=status)


@contextmanager
def span(directory: Path | None, name: str, **details):
    started = time.perf_counter()
    record_event(directory, "span_started", name=name, **details)
    status = "complete"
    try:
        yield
    except BaseException:
        status = "interrupted"
        raise
    finally:
        record_event(directory, "span_finished", name=name, status=status,
                     seconds=time.perf_counter() - started, **details)


@contextmanager
def retrieval_timer(directory, query, step):
    details = {"status": "complete"}
    started = time.perf_counter()
    try:
        yield details
    except BaseException as exc:
        details.update(status="interrupted", error=type(exc).__name__)
        raise
    finally:
        record_event(directory, "retrieval_step", query=query, step=step,
                     seconds=time.perf_counter()-started, **details)


def worker_steps(directory, query, tool, result):
    """Publish only durations measured for this invocation."""
    orchestration = result.get("orchestration_timing") or {}
    if "queue_seconds" in orchestration:
        record_event(directory, "retrieval_step", query=query, step=tool+"_queue",
                     seconds=orchestration["queue_seconds"], status="complete")
    if tool != "recall":
        return
    identity = result.get("identity") or {}
    ann = identity.get("ann") or {}
    cached = identity.get("cached_candidates") is True
    for key in ("index_ready", "bm25", "full_scan", "encode", "query_transfer", "faiss", "vector_read",
                "vector_transfer", "exact_score", "topk", "mapping"):
        seconds = ann.get(key+"_seconds", identity.get(key+"_seconds"))
        if seconds is not None:
            record_event(directory, "retrieval_step", query=query, step=key,
                         seconds=None if cached else seconds, status="cached" if cached else "complete")


class GenerationTiming:
    """First-token time includes prefill and the first decode step, not queueing."""
    def __init__(self, clock=time.perf_counter):
        self.clock = clock
        self.started = clock()
        self.first = None

    def first_token(self):
        if self.first is None:
            self.first = self.clock()

    def finish(self, generated_tokens: int):
        finished = self.clock()
        decode = finished - self.first if self.first is not None else None
        return {
            "generate_seconds": finished - self.started,
            "first_token_seconds": self.first - self.started if self.first is not None else None,
            "decode_seconds": decode,
            "decode_tokens_per_second": (generated_tokens - 1) / decode
            if decode and generated_tokens > 1 else None,
        }
