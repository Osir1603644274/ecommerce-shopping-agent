"""Meaningful fast-runtime boundaries; model stubs belong only to these tests."""
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
from test_search_agent_v2_commerce import boundary, java_browser, trading, client, seed, product
from agent.app.api import search_agent_v2 as api
from agent.app.search_agent_v2 import runtime, commerce
from agent.app.search_agent_v2.core import fresh_state
from agent.app.search_agent_v2.latency import OperationTimeout, run_with_timeout


def test_timed_out_phase_can_finish_cleanup_after_reply():
    async def scenario():
        started, release, retired = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_phase():
            started.set()
            try:
                await asyncio.Future()
            finally:
                await release.wait()
                retired.set()

        with pytest.raises(OperationTimeout):
            await run_with_timeout(slow_phase, .05)
        assert started.is_set() and not retired.is_set()
        release.set()
        await asyncio.wait_for(retired.wait(), 1)

    asyncio.run(scenario())


def test_recall_has_its_own_timeout_after_planning(monkeypatch, tmp_path):
    from agent.app.search_agent_v2 import phases

    async def run():
        planner_finished = asyncio.Event()
        stopped = asyncio.Event()

        async def lexical(query, **kwargs):
            assert planner_finished.is_set()
            return ["sku-1"], 0, False

        async def stalled_dense(*args):
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        runner = phases.LocalPhases(tmp_path, None)
        monkeypatch.setattr(phases, "bm25", lexical)
        monkeypatch.setattr(runner, "run", stalled_dense)
        monkeypatch.setattr(phases, "RECALL_TIMEOUT_SECONDS", .03)
        await asyncio.sleep(.06)
        planner_finished.set()
        result = await runner.recall("华为手机")
        assert result["routes"] == {"bm25": ["sku-1"], "dpr": []}
        assert result["identity"]["partial_recall"]
        await asyncio.wait_for(stopped.wait(), 1)

    asyncio.run(run())


def test_partial_recall_is_not_saved_as_full_candidate_pool():
    trace = {"query": "雨伞", "rrf_and_addback": ["kuaisearch:1"],
             "identity": {"partial_recall": True}}
    assert runtime.recall_pool("雨伞", [trace]) is None


def test_initial_planning_schema_cannot_select_a_product_ordinal():
    from agent.app.search_agent_v2.schemas import output_schema
    schema = output_schema("update_plan", {"state": {"shown": []}})
    references = schema["properties"]["update"]["properties"]["references"]
    assert references["maxItems"] == 0


def test_budget_query_still_uses_model_when_gpu_queue_is_busy(monkeypatch, tmp_path):
    from types import SimpleNamespace
    monkeypatch.setenv("SEARCH_AGENT_V2_MERGE_CALLS", "true")
    monkeypatch.setattr("agent.app.search_agent_v2.phases.GPU_QUEUE", SimpleNamespace(locked=lambda: True))
    calls = []
    async def llm(self, stage, payload, validate):
        calls.append(stage)
        return validate({"update": {"query": "华为畅享手机", "changes": [
            {"field": "budget", "value": {"max_cents": 120000}, "source_text": "1200元以内"}]},
            "decision": {"action": "answer", "text": "已记下预算。"}})

    monkeypatch.setattr(runtime.LocalPhases, "llm", llm)
    result = asyncio.run(runtime.run_turn(fresh_state(), "华为畅享手机，1200元以内的。", tmp_path,
                                         lambda event: None, fast_retrieval=True))
    assert calls == ["update_plan"]
    assert result["state"]["constraints"]["budget"] == {"max_cents": 120000}


def test_merged_call_applies_constraints_before_search(monkeypatch,tmp_path):
    monkeypatch.setenv('SEARCH_AGENT_V2_MERGE_CALLS','true')
    calls=[]
    class Phases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            calls.append(stage)
            assert stage=='update_plan'
            return validate({'update':{'query':'华为手机','changes':[
                {'field':'budget','op':'set','value':{'max_cents':100000},'source_text':'1000元以内'}]},
                'decision':{'action':'search', 'tool': 'local.search','reason':'找商品','search_query':'错误的旧查询'}})
    async def search(phases,query,constraints,*args):
        assert query=='华为手机' and constraints['budget']['max_cents']==100000
        return [],[],{'counts':{},'query':query}
    monkeypatch.setattr(runtime,'LocalPhases',Phases);monkeypatch.setattr(runtime,'search',search)
    original=fresh_state();before=copy.deepcopy(original)
    result=asyncio.run(runtime.run_turn(original,'华为手机1000元以内',tmp_path,lambda e:None))
    assert calls==['update_plan'] and result['merged_update_plan']
    assert result['answer_mode']=='verified_empty_summary'
    assert original==before


def test_invalid_joint_citation_is_replanned_before_commit(monkeypatch,tmp_path):
    monkeypatch.setenv('SEARCH_AGENT_V2_MERGE_CALLS','true');calls=[]
    class Phases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            calls.append(stage)
            if stage=='update_plan':return validate({'update':{},'decision':{
                'action':'answer','reason':'伪造引用','text':'商品很好','citations':[{'id':'kuaisearch:9','quote':'标题'}]}})
            assert 'validation_error' in payload
            return validate({'action':'answer','reason':'问候','text':'你好。'})
    monkeypatch.setattr(runtime,'LocalPhases',Phases)
    result=asyncio.run(runtime.run_turn(fresh_state(),'你好',tmp_path,lambda e:None))
    assert calls==['update_plan','plan'] and not result['products']


def test_history_owned_restore_requotes_and_retires_checkout(boundary,monkeypatch,java_browser):
    app,store,login=boundary
    async def task(_):return SimpleNamespace()
    monkeypatch.setattr(api,'get_task_state',task)
    class Catalog:
        def resolve(self,*args):return {}
        def close(self):pass
    monkeypatch.setattr('agent.app.search_agent_v2.assets.Catalog',Catalog)
    async def enrich(rows):return [{**p,'price_cents':999,'price_source':'local_simulated',
        'commerce':{'product_id':'1','currency':'CNY','available':1,'purchasable':True}} for p in rows]
    monkeypatch.setattr(commerce,'enrich',enrich)
    async def run():
        async with client(app) as c:
            login(c,'alice');key,_=await seed(c,store,'alice');vkey=key+':search-agent-v2'
            state=json.loads(store.values[vkey]);state['taskId']='alice-task';state['result']['state']=fresh_state()
            state['result']['state']['history']=[{'role':'user','content':'我的手机需求'}]
            store.values[vkey]=json.dumps(state)
            assert (await c.post('/api/commerce-demo/search-agent-v2/reset')).status_code==200
            # The shared fixture returns a fixed task ID; model real fresh IDs.
            fresh=json.loads(store.values[vkey]);fresh['taskId']='fresh-task';store.values[vkey]=json.dumps(fresh)
            listing=(await c.get('/api/commerce-demo/search-agent-v2/conversations')).json()
            assert any(r['title']=='我的手机需求' for r in listing['conversations'])
            w=json.loads(store.values[key]);w.update(selection={'old':True},checkout={'pending':False});store.values[key]=json.dumps(w)
            restored=await c.post('/api/commerce-demo/search-agent-v2/conversations/activate',json={'taskId':'alice-task'})
            assert restored.status_code==200,restored.text
            assert restored.json()['result']['products'][0]['price_cents']==999
            assert restored.json()['notice'] and json.loads(store.values[key])['selection'] is None
            assert (await c.post('/api/commerce-demo/search-agent-v2/conversations/activate',json={'taskId':'other-owner-task'})).status_code==404
            java_browser.checkouts['alice'] = {'pending': True}
            assert (await c.post('/api/commerce-demo/search-agent-v2/conversations/activate',json={'taskId':'fresh-task'})).status_code==409
            login(c,'bob');await c.get('/api/commerce-demo/workspace')
            assert (await c.post('/api/commerce-demo/search-agent-v2/conversations/activate',json={'taskId':'alice-task'})).status_code==404
    asyncio.run(run())


@pytest.mark.parametrize("keep_maps", [False, True])
def test_frozen_vector_row_boundaries_use_original_zero_based_ids(monkeypatch, keep_maps):
    import numpy as np
    from agent.app.search_agent_v2 import ann
    model=ann.FrozenVectors.__new__(ann.FrozenVectors)
    model.keep_maps=keep_maps
    model.shards=[{'start':1,'end':2,'rows':2},{'start':3,'end':4,'rows':2}];model.ends=[2,4]
    arrays=[np.array([[1]*768,[2]*768],dtype=np.float16),np.array([[3]*768,[4]*768],dtype=np.float16)]
    model.array=lambda n:arrays[n];model.release_except=lambda keep:None
    monkeypatch.setattr(ann,'TOTAL',4)
    assert model.get([0,1,2,3,2])[:,0].tolist()==[1,2,3,4,3]
    with pytest.raises(ValueError):model.get([4])


def test_file_backed_parking_preserves_model_objects_weights_and_buffers(monkeypatch,tmp_path):
    import torch
    from agent.app.search_agent_v2 import model_parking
    monkeypatch.setattr(model_parking,'FAST_DATA',tmp_path)
    model=torch.nn.Linear(3,2).eval();model.register_buffer('counter',torch.tensor([7],dtype=torch.int64))
    x=torch.tensor([[1.,2.,3.]]);before=model(x).detach().clone();identity=id(model)
    parking=model_parking.ModelParking();parking.park('toy',model,torch)
    assert id(model)==identity and torch.equal(model(x),before) and model.counter.item()==7
    assert not parking.maps['toy'].flags.writeable
    # Simulate separately allocated active-device weights, then park again.
    for parameter in model.parameters():parameter.data=parameter.detach().clone()
    parking.park('toy',model,torch)
    assert torch.equal(model(x),before) and len(parking.states)==1


def test_lossless_split_json_keeps_values_and_rejects_extra_objects():
    from agent.app.search_agent_v2.json_output import parse
    value,error,note=parse('{"update":{"references":[1,2]}},{"decision":{"action":"answer","text":"原话"}}','update_plan')
    assert not error and note and value['update']['references']==[1,2] and value['decision']['text']=='原话'
    assert parse('{"update":{}},{"decision":{}},{"extra":1}','update_plan')[0] is None
    assert parse('{"update":{}},{"decision":{}}','evaluate')[0] is None


def test_merged_comparison_prompt_only_contains_explicit_products(monkeypatch,tmp_path):
    monkeypatch.setenv('SEARCH_AGENT_V2_MERGE_CALLS','true')
    items=[{'id':f'kuaisearch:{i}','title':f'手机{i}','price_cents':100} for i in range(1,5)]
    state=fresh_state();state.update(shown=[p['id'] for p in items],evidence={p['id']:p for p in items})
    class Catalog:
        def resolve(self,*args):return {}
        def close(self):pass
    class Phases:
        def __init__(self,*args):pass
        async def llm(self,stage,payload,validate):
            assert stage=='update_plan'
            assert list(payload['evidence'])==['kuaisearch:1','kuaisearch:2']
            assert 'requested_ordinals' not in payload
            return validate({'update':{'references':[1,2]},'decision':{'action':'answer','reason':'按指代比较','text':'第1款标题为手机1。',
                'citations':[{'id':'kuaisearch:1','quote':'手机1'}]}})
    monkeypatch.setattr(runtime,'Catalog',Catalog);monkeypatch.setattr(runtime,'LocalPhases',Phases)
    result=asyncio.run(runtime.run_turn(state,'比较第一个和第二个',tmp_path,lambda e:None))
    assert [p['id'] for p in result['products']]==['kuaisearch:1','kuaisearch:2']
