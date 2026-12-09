"""Inspect persisted rounds without touching the running model or commerce."""
import asyncio
import json

from agent.app.search_agent_v2.turn_trace import turn_detail
from test_search_agent_v2_commerce import boundary, java_browser, client, seed, trading


PREFIX = '/api/commerce-demo/search-agent-v2/diagnostics/agent/'


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def test_live_proposal_replan_and_tool_completion_keep_the_recorded_order(tmp_path):
    proposal = {'update': {}, 'decision': {'action': 'search'}}
    write_json(tmp_path / '01-update_plan.output.json', {'results': [{'output': proposal}]})
    events = [{'event': 'phase_started', 'phase': '01-update_plan'},
              {'event': 'decision_replanned', 'action': 'search', 'query': '', 'error': '缺少检索词'},
              {'event': 'phase_started', 'phase': '02-plan'},
              {'event': 'action_allowed', 'action': 'read_products', 'product_ids': ['42']},
              {'event': 'read_products_started', 'invocation': 1, 'product_ids': ['42']}]
    (tmp_path / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
    live = turn_detail(tmp_path, {}, None)['steps']
    assert [s['stage'] for s in live] == ['update_plan', 'decision_replanned', 'plan',
                                          'action_allowed', 'read_products']
    assert live[0]['proposal']['empty'] and live[1]['stateQuery'] == ''
    assert live[1]['decision']['action'] == 'search' and live[1]['message'] == '缺少检索词'
    assert live[-1]['status'] is None and live[-1]['productIds'] == ['42']
    write_json(tmp_path / 'tool-1-read-products.json', {'request': {'name': 'read_products'}, 'products': [{'id': '42'}]})
    finished = turn_detail(tmp_path, {}, None)['steps']
    assert [s['id'] for s in finished] == [s['id'] for s in live]
    assert finished[-1]['status'] == 'complete' and finished[-1]['productCount'] == 1


def test_historical_card_resolves_only_its_published_batch_and_uses_fresh_offer(boundary, tmp_path):
    app, store, _ = boundary
    earlier, foreign = 'b' * 32, 'c' * 32
    for job, task in ((earlier, 'test-task'), (foreign, 'other-task')):
        directory = tmp_path / 'jobs' / job
        write_json(directory / 'interaction.json', dict(task_id=task, user='原需求', answer='原回答',
                                                       published=True, status='completed'))
        write_json(directory / 'result.json', dict(commerce_mode='local_offers_v1',
                   products=[{'id': 'kuaisearch:1', 'price_cents': 100}]))

    async def run():
        async with client(app) as guest:
            parent, body = await seed(guest, store)
            key = parent + ':search-agent-v2'
            state = json.loads(store.values[key])
            state['result']['state'] = {'history': [
                {'role': 'user', 'content': '原需求'}, {'role': 'assistant', 'content': '原回答'},
                {'role': 'user', 'content': '原需求'}, {'role': 'assistant', 'content': '原回答', 'jobId': body['jobId']}]}
            store.values[key] = json.dumps(state)
            root = '/api/commerce-demo/search-agent-v2/'
            batches = (await guest.get(root + 'product-history/test-task')).json()['batches']
            assert batches == [{'index': 1, 'jobId': earlier, 'products': [{'id': '1', 'price_cents': 100}]}]
            pick = {**body, 'historical': True, 'jobId': earlier}
            r = await guest.post(root + 'selection', json=pick)
            assert r.status_code == 200 and r.json()['selection']['product']['priceMinor'] == 12345
            for invalid in ({'jobId': foreign}, {'docid': '2'}, {'jobId': body['jobId']}, {'quantity': 3}):
                assert (await guest.post(root + 'selection', json={**pick, **invalid})).status_code == 409
            write_json(tmp_path / 'jobs' / earlier / 'interaction.json',
                       dict(task_id='test-task', published=False, status='cancelled'))
            assert (await guest.post(root + 'selection', json=pick)).status_code == 409

    asyncio.run(run())


def test_rejected_proposal_actual_search_and_commit_are_distinct(tmp_path):
    text = '算了，查苹果 iPhone 15 Pro 的手机壳。'
    before = {'query': '苹果手机', 'constraints': {'category': '手机', 'brand': {'include': ['苹果']}}, 'revision': 2,
              'pending_clarification': 'compatibility.model'}
    after = {'query': '苹果 iPhone 15 Pro 手机壳', 'revision': 3,
             'constraints': {'category': '手机壳', 'compatibility': {'brand': '苹果', 'model': 'iPhone 15 Pro'}}}
    write_json(tmp_path / 'turn.input.json', {'user': text, 'prior_state': before})
    write_json(tmp_path / '01-update_plan.output.json', {
        'engine': 'llama.cpp-b12110', 'model': r'D:\PRIVATE_DIR\qwen', 'quantization': 'Q4_K_M',
        'results': [{'raw': 'RAW_MODEL_OUTPUT', 'generated_tokens': 45, 'input_tokens': 355,
                     'timing': {'first_token_seconds': .18, 'prompt_cached_tokens': 0},
                     'output': {'update': {'query': '手机壳', 'new_topic': False}, 'decision': {'action': 'clarify'}}}],
    })
    write_json(tmp_path / '01-update_plan.validation.json', {'status': 'rejected', 'attempt': 1, 'error': '查询不能保留原品类'})
    write_json(tmp_path / '02-update_plan.output.json', {'results': [{'output': {
        'update': {'query': after['query'], 'new_topic': True, 'changes': [
            {'field': 'compatibility', 'value': after['constraints']['compatibility'], 'source_text': text}]},
        'decision': {'action': 'search'}}}]})
    write_json(tmp_path / '02-update_plan.validation.json', {'status': 'accepted', 'attempt': 2})
    write_json(tmp_path / '03-recall.input.json', {'tool': 'recall', 'query': after['query']})
    messages = [{'role': 'system', 'content': 'RAW_SYSTEM_PROMPT'}, {'role': 'user', 'content': text}]
    write_json(tmp_path / '01-update_plan.prompt.json', {'messages': messages})
    retry_messages = [*messages, {'role': 'assistant', 'content': 'RAW_MODEL_OUTPUT'},
                      {'role': 'user', 'content': '请根据校验提示修正输出'}]
    write_json(tmp_path / '02-update_plan.prompt.json', {'messages': retry_messages})
    write_json(tmp_path / 'result.json', {'state': after, 'decision': {'action': 'answer'}, 'searches': 1, 'tool_calls': 1,
        'trace': [{'query': after['query'], 'counts': {'bm25': 30, 'final': 5}}], 'answer_mode': 'verified_card_summary'})
    events = [{'event': 'phase_finished', 'phase': f'{i:02d}-{phase}', 'status': 'complete', 'seconds': time}
              for i, (phase, time) in enumerate([('update_plan', 1.2), ('update_plan', .9), ('recall', .5)], 1)]
    events.insert(2, {'event': 'compatibility_search', 'previous_action': 'clarify'})
    events.append({'event': 'listing_summary', 'model_evaluation_skipped': True, 'products': 5})
    (tmp_path / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')

    detail = turn_detail(tmp_path, {'user': text, 'status': 'completed', 'task_state_committed': True, 'published': True}, None)
    assert detail['before']['query'] == '苹果手机'
    assert detail['before']['constraints']['brand']['include'] == ['苹果']
    assert 'brand' not in detail['after']['constraints']
    assert detail['after']['constraints']['compatibility']['model'] == 'iPhone 15 Pro'
    assert detail['before']['pendingClarification'] == 'compatibility.model'
    assert detail['after']['pendingClarification'] is None
    rejected, accepted, override, recall, summary = detail['steps']
    assert rejected['proposal']['query'] == '手机壳' and rejected['decision']['action'] == 'clarify'
    assert rejected['validation']['status'] == 'rejected' and rejected['cachedPromptTokens'] == 0
    assert accepted['proposal']['newTopic'] and accepted['decision']['action'] == 'search'
    assert override['stage'] == 'compatibility_search' and override['previousAction'] == 'clarify'
    assert recall['query'] == after['query'] and summary['stage'] == 'listing_summary'
    assert detail['searches'] == [{'query': after['query'], 'counts': {'bm25': 30, 'final': 5}}]
    assert detail['decision']['action'] == 'answer' and detail['committed'] and detail['published']
    public = json.dumps(detail)
    assert all(value not in public for value in ('PRIVATE_DIR', 'RAW_MODEL_OUTPUT', 'RAW_SYSTEM_PROMPT'))
    first, retry, *tools = turn_detail(tmp_path, {}, None, include_model_io=True)['steps']
    assert first['messages'] == messages and first['rawOutput'] == 'RAW_MODEL_OUTPUT'
    assert retry['messages'] == retry_messages and retry['rawOutput'] is None
    assert all('messages' not in step and 'rawOutput' not in step for step in tools)


def test_missing_legacy_fields_and_cancellation_remain_unknown(tmp_path):
    current = {'status': 'cancelled', 'result': {'state': {'query': '上一轮查询'}, 'searches': 1}}
    detail = turn_detail(tmp_path, {'task_state_committed': False, 'published': False}, current)
    assert detail['before'] is None and detail['after'] is None and detail['searchCount'] is None
    assert detail['committed'] is False and detail['published'] is False
    detail = turn_detail(tmp_path, {}, {'status': 'completed', 'result': {'state': {'query': ''}, 'searches': 0}})
    assert detail['before'] is None and detail['after']['query'] == '' and detail['searchCount'] == 0
    assert detail['committed'] and not detail['steps']


def test_turn_routes_keep_guest_adoption_archives_and_accounts_isolated(boundary, tmp_path):
    app, store, login = boundary
    current_job, previous_job, archived_job, foreign_job = (ch * 32 for ch in 'abcd')
    jobs = tmp_path / 'jobs'
    for job, task, text in [(current_job, 'test-task', '这轮'), (previous_job, 'test-task', '上一轮'),
                            (archived_job, 'archived-task', '归档轮次'), (foreign_job, 'other-task', '别人的数据')]:
        write_json(jobs / job / 'interaction.json', {'task_id': task, 'status': 'completed', 'user': text,
                                                   'owner_ref': 'old-guest-key'})

    async def run():
        async with client(app) as guest, client(app) as other:
            parent, _ = await seed(guest, store)
            store.values[parent + ':search-agent-v2:history'] = json.dumps({'conversations': [
                {'taskId': 'archived-task', 'jobId': archived_job, 'status': 'completed', 'result': {'state': {'query': ''}}}]})
            page = await guest.get(PREFIX + 'test-task?limit=1')
            assert page.status_code == 200 and page.headers['cache-control'] == 'no-store'
            assert page.json()['turns'][0]['jobId'] == current_job and page.json()['nextOffset'] == 1
            assert page.json()['turns'][0]['number'] is None
            assert (await guest.get(PREFIX + 'test-task?offset=1&limit=1')).json()['turns'][0]['jobId'] == previous_job
            detail = await guest.get(PREFIX + f'test-task/{previous_job}')
            assert detail.status_code == 200 and detail.json()['user'] == '上一轮' and 'owner_ref' not in detail.text
            assert (await guest.get(PREFIX + f'test-task/{foreign_job}')).status_code == 404
            assert (await guest.get(PREFIX + 'test-task/not-a-job')).status_code == 404
            assert (await guest.get(PREFIX + f'test-task/{archived_job}')).status_code == 404
            assert (await guest.get(PREFIX + f'archived-task/{archived_job}')).status_code == 200

            login(guest, 'inspector-owner')
            assert (await guest.get('/api/commerce-demo/workspace')).status_code == 200
            assert (await guest.get(PREFIX + f'archived-task/{archived_job}')).status_code == 200
            assert (await guest.get(PREFIX + f'test-task/{previous_job}')).status_code == 200

            login(other, 'other-account')
            assert (await other.get('/api/commerce-demo/workspace')).status_code == 200
            assert (await other.get(PREFIX + 'test-task')).status_code == 404
            assert (await other.get(PREFIX + f'test-task/{previous_job}')).status_code == 404
            assert (await other.get(PREFIX + f'test-task/{previous_job}?model_io=true')).status_code == 404
            assert (await other.get(PREFIX + f'archived-task/{archived_job}')).status_code == 404

    asyncio.run(run())
