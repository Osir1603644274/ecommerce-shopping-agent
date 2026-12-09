"""Timeouts and cancellation for individual shopping operations."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time

RECALL_TIMEOUT_SECONDS = 4.7
MODEL_WORKER_TIMEOUT_SECONDS = 900
_retiring = set()
_log = logging.getLogger(__name__)


class OperationTimeout(TimeoutError):
    pass


def cancel_pending(tasks):
    """Return promptly while the worker keeps its lease until cancellation is safe."""
    def finished(task):
        _retiring.discard(task)
        if not task.cancelled() and (error := task.exception()):
            _log.warning("Timed-out search phase cleanup failed: %s", type(error).__name__)

    for task in tasks:
        if task.done():
            if not task.cancelled():
                task.exception()
        else:
            _retiring.add(task)
            task.add_done_callback(finished)
            task.cancel()


async def run_with_timeout(work, seconds):
    """Give this operation its own timeout, including its queue wait."""
    task = asyncio.create_task(work())
    try:
        done, _ = await asyncio.wait((task,), timeout=seconds)
        if task not in done:
            raise OperationTimeout()
        return task.result()
    finally:
        cancel_pending((task,))


_lexical_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="v2-bm25")
_lexical = None


def _bm25(query, cancelled):
    from .ann import Lexical
    global _lexical
    if cancelled.is_set():
        raise InterruptedError("Lexical search cancelled")
    if _lexical is None:
        _lexical = Lexical()
    return _lexical.search(query, cancelled)


async def bm25(query, *, with_cache_status=False):
    started = time.perf_counter()
    cancelled = threading.Event()
    try:
        ids = await asyncio.get_running_loop().run_in_executor(_lexical_executor, _bm25, query, cancelled)
        result = (ids, time.perf_counter() - started)
        return (*result, False) if with_cache_status else result
    finally:
        cancelled.set()
