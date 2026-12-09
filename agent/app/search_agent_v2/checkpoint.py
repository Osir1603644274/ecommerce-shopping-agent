"""Private, job-scoped receipts for deterministic recovery of read-only guide steps."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from .telemetry import record_event


_active = ContextVar("guide_checkpoint", default=None)


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _write(path, value):
    # Write aside and replace. A killed process cannot leave a half-confirmed receipt.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        partial = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            partial.unlink(missing_ok=True)
            raise
    try:
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def claim(directory):
    """One live worker per local job. The OS releases this lock even on hard exit."""
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / "worker.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def remember_publication(directory, owner, lease):
    # A digest is only proof of which lease covered this job. Never persist the lock token.
    _write(directory/"publication.json", {"lease":_digest([owner, directory.name, lease])})


async def recover_publication(directory, owner, redis, unlock):
    """Compare-delete only this job's abandoned publication lease, never a successor's."""
    path = directory/"publication.json"
    if not path.is_file():
        return False
    handle = claim(directory)
    if handle is None:
        return False
    with handle:
        try:
            expected = json.loads(path.read_bytes())["lease"]
        except (OSError, KeyError, ValueError, TypeError):
            return False
        lease = await redis.get(owner+":lock")
        if not isinstance(lease, str) or _digest([owner, directory.name, lease]) != expected:
            return False
        if not await redis.eval(unlock, 1, owner+":lock", lease):
            return False
        record_event(directory, "checkpoint_publication_recovered")
        return True


class Checkpoint:
    def __init__(self, directory, owner, task, body):
        self.directory = directory
        self.binding = dict(version=1, owner=hashlib.sha256(owner.encode()).hexdigest(),
                            job=directory.name, task=task.task_id, revision=task.revision,
                            request=body.request_id, input=_digest([body.message, body.replay_id]),
                            merged=os.getenv("SEARCH_AGENT_V2_MERGE_CALLS") == "true",
                            fast=os.getenv("SEARCH_AGENT_V2_LOW_LATENCY") == "true")
        self.position = 0
        self.chain = _digest(self.binding)
        self.reused = 0

    def initialize(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        _write(self.directory/"checkpoint.json", {"binding": self.binding, "created": time.time()})

    def matches(self):
        try:
            saved = json.loads((self.directory/"checkpoint.json").read_bytes())
            return saved["binding"] == self.binding
        except (KeyError, TypeError, ValueError, OSError):
            return False

    @contextmanager
    def activate(self):
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    async def read(self, name, inputs, invoke):
        self.position += 1
        index = self.position
        signature = _digest([self.chain, index, name, inputs])
        path = self.directory/f"checkpoint-{index:03}.json"
        if path.is_file():
            saved = json.loads(path.read_bytes())
            if saved["signature"] == signature:
                result = saved["result"]
                if saved["digest"] != _digest(result):
                    raise ValueError("导购检查点校验失败")
                self.chain = _digest([signature, saved["digest"]])
                self.reused += 1
                record_event(self.directory,"checkpoint_reused",step=name,position=index,
                             saved_at=saved["saved_at"])
                return result
        record_event(self.directory, "checkpoint_entered", step=name, position=index)
        # Avoid double counting nested worker calls inside a saved composite read.
        token = _active.set(None)
        try:
            result = await invoke()
        finally:
            _active.reset(token)
        digest = _digest(result)
        _write(path, dict(signature=signature, step=name, result=result, digest=digest, saved_at=time.time()))
        self.chain = _digest([signature, digest])
        record_event(self.directory,"checkpoint_saved",step=name,position=index)
        return result


async def read_step(name, inputs, invoke):
    checkpoint = _active.get()
    return await checkpoint.read(name, inputs, invoke) if checkpoint else await invoke()


def capture_state(state):
    checkpoint = _active.get()
    if checkpoint:
        _write(checkpoint.directory/"checkpoint-state.json", dict(
            query=state["query"], constraints=state["constraints"], shown=state.get("shown", []),
            references=state.get("references", []), position=checkpoint.position))


def bind_phases(phases):
    """Replay raw worker outputs through current validators. Never reuse live Java quotes."""
    if _active.get() is None:
        return
    run = phases.run

    async def run_once(kind, payload):
        async def invoke():
            result = await run(kind, payload)
            return {"sequence": phases.sequence, "result": result}
        stage = payload.get("stage") or payload.get("tool")
        row = await read_step(f"{kind}.{stage}", payload, invoke)
        phases.sequence = row["sequence"]
        return row["result"]

    phases.run = run_once
    if hasattr(phases, "recall"):
        recall = phases.recall

        async def recall_once(query):
            async def invoke():
                result = await recall(query)
                return {"sequence": phases.sequence, "result": result}
            row = await read_step("local.recall", [query, getattr(phases, "account_terms", ())], invoke)
            phases.sequence = row["sequence"]
            if row["result"]["identity"].get("partial_recall"):
                phases.limited.add("recall")
            return row["result"]

        phases.recall = recall_once


async def jd_read(execute, action, query, constraints, shown, directory, offset, on_dispatch, **options):
    calls = 0
    def count():
        nonlocal calls
        calls += 1
        on_dispatch()
    async def invoke():
        rows = await execute(action, query, constraints, shown, directory, offset, count, **options)
        return {"calls": calls, "rows": rows}
    saved = await read_step(action.tool, [action.model_dump(), query, constraints, shown, options], invoke)
    for _ in range(saved["calls"] - calls):
        on_dispatch()
    return saved["rows"]
