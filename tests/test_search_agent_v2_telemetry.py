import asyncio
import json
from types import SimpleNamespace

from agent.app.api import search_agent_v2 as api
from agent.app.search_agent_v2 import runtime
from agent.app.search_agent_v2.core import fresh_state
from agent.app.search_agent_v2.telemetry import GenerationTiming, InteractionLog, record_event


def test_empty_query_is_replanned_without_claiming_a_search(monkeypatch, tmp_path):
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    stages = []
    class Phases:
        def __init__(self, *args): pass
        async def llm(self, stage, payload, validate):
            stages.append(stage)
            if stage == "update_plan":
                return validate({"update": {}, "decision": {"action": "search", "tool": "local.search", "reason": "寻找商品"}})
            assert "非空商品检索词" in payload["validation_error"]
            return validate({"action": "answer", "reason": "回应问候", "text": "你好！有什么购物需求？"})
    async def forbidden_search(*args):
        raise AssertionError("An empty shopping query must not execute retrieval")
    monkeypatch.setattr(runtime, "LocalPhases", Phases)
    monkeypatch.setattr(runtime, "search", forbidden_search)
    original = fresh_state()
    result = asyncio.run(runtime.run_turn(original, "你好。", tmp_path, lambda e: None))
    assert stages == ["update_plan", "plan"]
    assert result["decision"]["text"].startswith("你好")
    assert result["searches"] == result["tool_calls"] == 0
    assert original == fresh_state()


def test_generation_timing_separates_first_token_and_subsequent_decode():
    ticks = iter([10., 12., 15.])
    timing = GenerationTiming(clock=lambda: next(ticks))
    timing.first_token()
    timing.first_token()  # Later stopping checks cannot move the first-token mark.
    measured = timing.finish(7)
    assert measured == {"generate_seconds": 5., "first_token_seconds": 2.,
                        "decode_seconds": 3., "decode_tokens_per_second": 2.}


def test_cancelled_execution_has_a_durable_record_even_if_redis_write_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "DATA", tmp_path)
    job = "b" * 32
    journal = InteractionLog(tmp_path / "jobs" / job)
    journal.start(user="你好。", task_id="task")
    async def cancelled(*args):
        raise asyncio.CancelledError()
    async def broken_load(*args):
        raise OSError("Redis unavailable")
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def unlocked(*args):
        yield
    monkeypatch.setattr(api, "run_turn", cancelled)
    monkeypatch.setattr(api.ws, "_load", broken_load)
    monkeypatch.setattr(api.ws, "_lock", unlocked)
    async def scenario():
        try:
            await api.execute("owner", job, SimpleNamespace(message="你好。", replay_id=None),
                              SimpleNamespace(domain_state={"searchAgentV2": fresh_state()}))
        except OSError:
            pass
    asyncio.run(scenario())
    saved = json.loads((tmp_path / "jobs" / job / "interaction.json").read_text(encoding="utf-8"))
    assert saved["status"] == "cancelled" and saved["user"] == "你好。"
    assert not saved["task_state_committed"] and not saved["published"]
    assert saved["finished_at_utc"]


def test_record_write_failure_cannot_break_an_answer(monkeypatch, tmp_path):
    from agent.app.search_agent_v2 import telemetry
    def no_disk(*args):
        raise OSError("Disk full")
    monkeypatch.setattr(telemetry, "dump", no_disk)
    InteractionLog(tmp_path).start(user="手机")
    record_event(tmp_path, "answer", text="已找到商品")
    assert json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])["text"] == "已找到商品"


def test_prepared_cache_restores_meta_parameters_and_nonpersistent_buffers(monkeypatch, tmp_path):
    import torch
    from agent.app.search_agent_v2 import model_parking
    monkeypatch.setattr(model_parking,"FAST_DATA",tmp_path)
    class Toy(torch.nn.Module):
        def __init__(self,device):
            super().__init__()
            self.linear=torch.nn.Linear(3,2,device=device)
            self.register_buffer('positions',torch.arange(3,device=device),persistent=False)
        def forward(self,x):return self.linear(x)
    original=Toy('cpu').eval();x=torch.tensor([[1.,2.,3.]])
    expected=original(x).detach().clone()
    model_parking.ModelParking().park('toy',original,torch)
    restored=Toy('meta').eval();parking=model_parking.ModelParking()
    parking.restore('toy',restored,torch)
    assert torch.equal(restored(x),expected)
    assert restored.positions.tolist()==[0,1,2]
    assert not parking.maps['toy'].flags.writeable


def test_parking_preserves_tied_embedding_and_output_weights(monkeypatch, tmp_path):
    import torch
    from agent.app.search_agent_v2 import model_parking
    monkeypatch.setattr(model_parking,'FAST_DATA',tmp_path)
    class Tied(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.embedding=torch.nn.Embedding(8,4)
            self.output=torch.nn.Linear(4,8,bias=False)
            self.output.weight=self.embedding.weight
        def forward(self,x):return self.output(self.embedding(x))
    model=Tied().eval();x=torch.tensor([[1,2]])
    expected=model(x).detach().clone();parking=model_parking.ModelParking()
    parking.park('qwen',model,torch)
    assert model.embedding.weight is model.output.weight
    assert torch.equal(model(x),expected)
