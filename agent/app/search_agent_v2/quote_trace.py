"""Per-batch, monotonic quote progress written before each blocking operation."""
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import time
from uuid import uuid4
from .telemetry import record_event

@dataclass
class QuoteBatch:
    directory: Path
    size: int
    id: str = field(default_factory=lambda: str(uuid4()))
    stage: str = "queued"
    started: float = field(default_factory=time.perf_counter)
    attempts: int = 0

    def dispatch(self):
        self.attempts += 1
        request_id = self.id if self.attempts == 1 else str(uuid4())
        self.mark("http_dispatch", attempt=self.attempts, traceId=request_id)
        return request_id

    def mark(self, stage, **details):
        self.stage = stage
        record_event(self.directory, "quote_batch", batchId=self.id, count=self.size, stage=stage,
                     elapsedMs=round((time.perf_counter()-self.started)*1000, 2), **details)

current_batch: ContextVar[QuoteBatch | None] = ContextVar("current_quote_batch", default=None)

def mark(stage):
    batch = current_batch.get()
    if batch:
        batch.mark(stage)
