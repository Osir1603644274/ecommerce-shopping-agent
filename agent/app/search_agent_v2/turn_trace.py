"""Read-only projection of the existing SearchAgent interaction records."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
import re

JOB_ID = re.compile(r"[a-f0-9]{32}")
PHASE = re.compile(r"\d{2,}-(update_plan|update|plan|evaluate|phone_compare|recall|colbert|ce|din)")
MODEL_STAGES = {"update_plan", "update", "plan", "evaluate", "phone_compare"}
FIELDS = ("category", "brand", "compatibility", "budget", "condition")
COUNTS = ("bm25", "dpr", "union", "conflicts", "eligible_deduplicated", "colbert", "rrf_shortlist", "catalog_shortlist", "shown_shortlist", "final")
SPAN_NAMES = {"jd_search_phones", "jd_get_phone", "purchase_history", "purchase_product", "catalog_scope", "shown_scope", "refresh_previous_quotes", "catalog_read", "commerce_quote", "task_state_commit", "publish_result"}
EVENT_NAMES = {"decision_replanned", "listing_summary", "listing_cards", "extractive_fallback", "transaction_guidance",
               "compatibility_model_required", "new_topic_search", "compatibility_search",
               "filter_search", "revised_query_search", "candidate_pool_reused",
               "time_budget_fallback", "deadline_reached", "recall_route_failed",
               "evidence_decision", "evidence_evaluation_fallback", "action_allowed", "direct_reply"}
SPAN_NAMES.update({"load_skill", "get_phone_knowledge"})
EVENT_NAMES.update({"checkpoint_reused", "checkpoint_resumed", "checkpoint_paused", "checkpoint_publication_recovered",
                    "phone_knowledge_failed", "phone_comparison_failed", "skill_load_failed"})
RECORD_LIMIT = 8 * 1024 * 1024


def _object(value):
    return value if isinstance(value, dict) else {}


def _array(value):
    return value if isinstance(value, list) else []


def _text(value, limit=500):
    return value[:limit] if isinstance(value, str) else None


def _strings(value, count=10, limit=120):
    return [item[:limit] for item in _array(value)[:count] if isinstance(item, str)]


def _count(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def _number(value):
    return value if _count(value) is not None or type(value) is float and math.isfinite(value) and value >= 0 else None


def _flag(value):
    return value if isinstance(value, bool) else None


def _short_error(value):
    return (_text(value, 300) or '').split('\n', 1)[0] or None


def _read(path):
    try:
        with path.open('rb') as stream:
            value = stream.read(RECORD_LIMIT + 1)
        return value if len(value) <= RECORD_LIMIT else b''
    except OSError:
        return b''


def read_turn_metadata(directory: Path):
    return _json(directory / 'interaction.json')


def published_cards(jobs, task_id, job):
    if not JOB_ID.fullmatch(job):
        return []
    directory = jobs / job
    meta = read_turn_metadata(directory)
    if meta.get('task_id') != task_id or meta.get('published') is not True or meta.get('status') != 'completed':
        return []
    result = _json(directory / 'result.json')
    if result.get('commerce_mode') not in ('local_offers_v1','jd_phone_dataset'):
        return []
    return result.get('products', [])


def historical_lists(jobs, conversation):
    history = ((conversation.get('result') or {}).get('state') or {}).get('history', [])
    known_jobs = {message['jobId'] for message in history if message.get('jobId')}
    legacy = []
    if any(m.get('role') == 'assistant' and not m.get('jobId') for m in history):
        for directory in _paths(jobs):
            if directory.name not in known_jobs and JOB_ID.fullmatch(directory.name):
                meta = read_turn_metadata(directory)
                if meta.get('task_id') == conversation['taskId'] and meta.get('published') is True:
                    legacy.append((meta.get('accepted_at_utc', ''), directory.name, meta))
        legacy.sort(reverse=True)
    batches = []
    for i in reversed(range(1, len(history))):
        message = history[i]
        if message.get('role') != 'assistant':
            continue
        job = message.get('jobId')
        if not job:
            for index, (_, candidate, meta) in enumerate(legacy):
                if (meta.get('user') == history[i-1].get('content')
                        and meta.get('answer') == message.get('content')):
                    job = candidate
                    legacy = legacy[index+1:]
                    break
        if not job or (job == conversation.get('jobId') and conversation.get('status') == 'completed'):
            continue
        cards = published_cards(jobs, conversation['taskId'], job)
        if cards:
            batches.append(dict(index=i, jobId=job, products=cards))
    return batches


def _json(path):
    try:
        return _object(json.loads(_read(path)))
    except (ValueError, UnicodeError):
        return {}


def read_events(directory):
    rows = []
    for line in _read(directory / 'events.jsonl').splitlines():
        try:
            rows.append(_object(json.loads(line)))
        except (ValueError, UnicodeError):
            # A running job can be appending its final line when we read it.
            continue
    return rows


def _paths(directory):
    try:
        return list(directory.iterdir())
    except OSError:
        return []


def retrieval_steps(events, result=None):
    rows = [{"query": _text(e.get("query"), 300), "step": _text(e.get("step"), 40),
             "status": _text(e.get("status"), 30), "seconds": _number(e.get("seconds")),
             "reason": _text(e.get("reason"), 60)}
            for e in events if e.get("event") == "retrieval_step"]
    if rows:
        return rows
    for trace in _array(_object(result).get("trace")):
        query = _text(_object(trace).get("query"), 300)
        if not query:
            continue
        identity = _object(trace.get("identity"))
        lexical = _number(identity.get("bm25_seconds"))
        if lexical is not None:
            rows.append(dict(query=query, step="bm25", seconds=lexical, status="recorded"))
        cached = identity.get("cached_candidates") is True
        for field, step in (("encode_seconds","historical_encode"), ("pq_seconds","historical_pq"),
                            ("original_vector_seconds","historical_vectors"), ("ann_seconds","ann_total")):
            value = _number(_object(identity.get("ann")).get(field))
            if value is not None:
                rows.append(dict(query=query, step=step, seconds=None if cached else value,
                                 status="cached" if cached else "recorded"))
    return rows


def diagnostic_events(directory):
    events = read_events(directory)
    timing = retrieval_steps(events)
    if not timing:
        timing = retrieval_steps([], _json(directory / "result.json"))
    return [e for e in events if e.get("event") in ("quote_batch","quote_skipped")], timing


def _turn_item(job_id, meta, current=None):
    current = current or {}
    return {
        'jobId': job_id,
        'acceptedAt': _text(meta.get('accepted_at_utc'), 45),
        'user': _text(meta.get('user'), 1500) or _text(current.get('message'), 1500),
        'status': _text(current.get('status') or meta.get('status'), 24),
    }


def _accepted_timestamp(row):
    try:
        value = datetime.fromisoformat(row['acceptedAt'] or '')
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OSError, OverflowError):
        return 0


def list_turns(jobs: Path, conversation: dict, offset: int, limit: int):
    latest = conversation.get('jobId')
    rows = []
    for directory in _paths(jobs):
        if not JOB_ID.fullmatch(directory.name):
            continue
        meta = read_turn_metadata(directory)
        if meta.get('task_id') == conversation['taskId']:
            rows.append(_turn_item(directory.name, meta, conversation if directory.name == latest else None))
    if (isinstance(latest, str) and JOB_ID.fullmatch(latest) and all(row['jobId'] != latest for row in rows)
            and not read_turn_metadata(jobs / latest)):
        # Older snapshots did not write ownership metadata. The current snapshot
        # itself names its latest job, so it is safe to show that one entry.
        rows.append(_turn_item(latest, {}, conversation))
    rows.sort(key=lambda row: (row['jobId'] == latest, _accepted_timestamp(row), row['jobId']), reverse=True)
    total = len(rows)
    dated = all(_accepted_timestamp(row) > 0 for row in rows)
    return {
        'turns': [{**row, 'number': total - index if dated else None}
                  for index, row in enumerate(rows[offset:offset + limit], offset)],
        'nextOffset': offset + limit if offset + limit < total else None,
    }


def _constraint(field, value, proposal=False):
    if field in ('category', 'condition'):
        return _text(value, 120)
    if not isinstance(value, dict):
        return None
    if field == 'brand':
        return {key: _strings(value.get(key)) for key in ('include', 'exclude') if not proposal or key in value}
    if field == 'compatibility':
        return {key: text for key in ('brand', 'model') if (text := _text(value.get(key), 120)) is not None}
    return {key: _count(value[key]) for key in ('min_cents', 'max_cents', 'target_cents')
            if key in value and (_count(value[key]) is not None or proposal and value[key] is None)}


def _state(value):
    if not isinstance(value, dict):
        return None
    raw = value.get('constraints')
    constraints = None
    if isinstance(raw, dict):
        constraints = {key: projected for key in FIELDS if (projected := _constraint(key, raw.get(key))) is not None}
    return {
        'query': _text(value.get('query'), 300),
        'constraints': constraints,
        'revision': _count(value.get('revision')),
        'references': _strings(value['references']) if isinstance(value.get('references'), list) else None,
        'shownCount': len(value['shown']) if isinstance(value.get('shown'), list) else None,
        'evidenceCount': len(value['evidence']) if isinstance(value.get('evidence'), dict) else None,
        'pendingClarification': 'compatibility.model' if value.get('pending_clarification') == 'compatibility.model' else None,
    }


def _proposal(output, stage, user):
    update = output.get('update') if stage == 'update_plan' else output
    if not isinstance(update, dict):
        return None
    changes = []
    for change in _array(update.get('changes'))[:len(FIELDS)]:
        field = _object(change).get('field')
        if field not in FIELDS:
            continue
        source = _text(change.get('source_text'))
        changes.append({
            'field': field,
            'op': change.get('op') if change.get('op') in ('set', 'remove') else None,
            'value': _constraint(field, change.get('value'), proposal=True),
            'source': source if source and user and source in user else None,
        })
    return {
        'empty': not update,
        'query': _text(update.get('query'), 300),
        'newTopic': _flag(update.get('new_topic')),
        'changes': changes,
    }


def _decision(value):
    value = _object(value)
    action = value.get('action')
    if action not in ('answer', 'clarify', 'search', 'read_products'):
        return None
    return {
        'action': action,
        **({'tool': value['tool']} if isinstance(value.get('tool'), str) else {}),
        'searchQuery': _text(value.get('title_keyword') or value.get('search_query'), 300),
        'productIds': _strings(value.get('product_ids')),
        **({'readContext':value['read_context']} if value.get('action') == 'read_products'
           and value.get('read_context') in ('product','requirements','task','continue','cheaper') else {}),
    }


def _model_step(output, stage, validation, user):
    run = _object(next(iter(_array(output.get('results'))), None))
    result = _object(run.get('output'))
    timing = _object(run.get('timing'))
    model = _text(output.get('model'), 300)
    return {
        'model': re.split(r'[/\\]', model)[-1] if model else None,
        'engine': _text(output.get('engine'), 80),
        'quantization': _text(output.get('quantization'), 25),
        'inputTokens': _count(run.get('input_tokens')),
        'outputTokens': _count(run.get('generated_tokens')),
        'firstTokenSeconds': _number(timing.get('first_token_seconds')),
        'tokensPerSecond': _number(timing.get('decode_tokens_per_second')),
        'cachedPromptTokens': _count(timing.get('prompt_cached_tokens')),
        'validation': {'status': _text(validation.get('status'), 20), 'attempt': _count(validation.get('attempt')),
                       'message': _short_error(validation.get('error'))} if validation else None,
        'proposal': _proposal(result, stage, user) if isinstance(run.get('output'), dict) and stage in ('update', 'update_plan') else None,
        'decision': _decision(result.get('decision') if stage == 'update_plan' else result) if stage != 'update' else None,
    }


def _phase_step(directory, name, measurement, user):
    stage = name.split('-', 1)[1]
    phase_input = _json(directory / f'{name}.input.json')
    output = _json(directory / f'{name}.output.json')
    step = {
        'id': name,
        'kind': 'model' if stage in MODEL_STAGES else 'tool',
        'stage': stage,
        'status': _text(measurement.get('status'), 20),
        'seconds': _number(measurement.get('seconds')),
        'queueSeconds': _number(_object(output.get('orchestration_timing')).get('queue_seconds')),
    }
    if stage in MODEL_STAGES:
        step.update(_model_step(output, stage, _json(directory / f'{name}.validation.json'), user))
        payload = _object(phase_input.get("payload"))
        if stage == "evaluate" and payload.get("read_context") in ("product","requirements","continue"):
            req = _object(payload.get("requirements"))
            step["readContext"] = {"scope":payload["read_context"],
                                   "ordinals":[card["display_index"] for card in _object(payload.get("evidence")).values()
                                               if isinstance(card,dict) and type(card.get("display_index")) is int],
                                   "requests":_strings(req.get("user_requests"), count=2, limit=300),
                                   "preferences":_strings(req.get("active_preferences")),
                                   "budget":_object(req.get("budget_yuan"))}
    else:
        step['query'] = _text(phase_input.get('query'), 300)
        if isinstance(phase_input.get('products'), list):
            step['productCount'] = len(phase_input['products'])
        if stage == 'recall':
            routes = _json(directory / f'{name}.routes.json') or _object(output.get('routes'))
            step['counts'] = {route: len(ids) for route, ids in routes.items()
                              if route in ('bm25', 'dpr') and isinstance(ids, list)}
    return step


def _steps(directory, events, files, result, user):
    measurements = {}
    for row in [*_array(result.get('phase_timings')), *events]:
        name = _object(row).get('phase')
        if isinstance(name, str) and PHASE.fullmatch(name) and 'status' in row:
            measurements[name] = row
    steps, recorded = [], set()
    active_spans = {}
    read_ids = set()

    def add_phase(name):
        if isinstance(name, str) and PHASE.fullmatch(name) and name not in recorded:
            recorded.add(name)
            if steps and steps[-1]['stage'] == 'decision_replanned' and name.endswith('-plan'):
                # Older journals stored the rejected plan and state only in the repair request.
                repair = _object(_json(directory / f'{name}.input.json').get('payload'))
                if repair.get('validation_error') and steps[-1].get('stateQuery') is None:
                    steps[-1].update(stateQuery=_text(_object(repair.get('state')).get('query'), 300),
                                     decision=_decision(repair.get('invalid_output')))
            steps.append(_phase_step(directory, name, measurements.get(name, {}), user))

    for index, event in enumerate(events):
        kind, name = event.get('event'), event.get('name')
        if kind in ('phase_started', 'phase_finished'):
            add_phase(event.get('phase'))
        elif kind in ('span_started', 'span_finished') and name in SPAN_NAMES:
            row = active_spans.pop(name, None) if kind == 'span_finished' else None
            if row is None:
                row = {'id': f'event-{index}', 'kind': 'span', 'stage': name}
                steps.append(row)
            if event.get('query'):
                row['query'] = _text(event.get('query'), 300)
            row.update(status=_text(event.get('status'), 20), seconds=_number(event.get('seconds')),
                       productCount=_count(event.get('products', event.get('candidate_ids'))))
            if kind == 'span_started':
                active_spans[name] = row
        elif kind == 'read_products_started' and _count(event.get('invocation')) is not None:
            key = f"tool-{event['invocation']}-read-products"
            read_ids.add(key)
            items = _json(directory / (key + '.json')).get('products')
            steps.append({'id': key, 'kind': 'tool', 'stage': 'read_products',
                          'status': 'complete' if isinstance(items, list) else None,
                          'productIds': _strings(event.get('product_ids')),
                          'productCount': len(items) if isinstance(items, list) else None})
        elif kind in EVENT_NAMES:
            steps.append({'id': f'event-{index}', 'kind': 'event', 'stage': kind,
                          'message': _short_error(event.get('error') or event.get('reason') or event.get('step')),
                          'productCount': _count(event.get('products')),
                          'previousAction': event.get('previous_action') if event.get('previous_action')
                              in ('answer', 'clarify', 'search', 'read_products') else None,
                          'decision': _decision(event),
                          'stateQuery': _text(event.get('query'), 300),
                          'deviceBrand': _text(event.get('device_brand'), 80)})

    for name in sorted(set(measurements) | {path.name.removesuffix('.input.json') for path in files
                                            if path.name.endswith('.input.json')}):
        add_phase(name)

    # A successful read is recorded just before its evaluator receives the results.
    for path in sorted(files):
        if path.stem in read_ids or not re.fullmatch(r'tool-\d+-read-products\.json', path.name):
            continue
        record = _json(path)
        request = _object(record.get('request'))
        if request.get('name') == 'read_products' and request.get('tool') != 'jd.get_phone':
            index = next((i for i, step in enumerate(steps) if step['stage'] == 'evaluate'), len(steps))
            steps.insert(index, {'id': path.stem, 'kind': 'tool', 'stage': 'read_products', 'status': 'complete',
                                 'productIds': _strings(request.get('product_ids')),
                                 'productCount': len(record['products']) if isinstance(record.get('products'), list) else None})
    return steps


def turn_detail(directory: Path, meta: dict, current: dict | None, include_model_io=False):
    """Project verified artifacts after the caller has checked conversation ownership."""
    current = current or {}
    accepted = current.get('status') == 'completed'
    recorded_input = _json(directory / 'turn.input.json')
    result = _json(directory / 'result.json') or (_object(current.get('result')) if accepted else {})
    files = _paths(directory)
    before = _state(recorded_input.get('prior_state'))
    if before is None:
        for path in sorted(files):
            if re.fullmatch(r'\d{2,}-(?:update_plan|update)\.input\.json', path.name):
                before = _state(_object(_json(path).get('payload')).get('state'))
                break
    item = _turn_item(directory.name, meta, current)
    if item['user'] is None:
        item['user'] = _text(recorded_input.get('user'), 1500)
    events = read_events(directory)
    steps = _steps(directory, events, files, result, item['user'])
    if include_model_io:
        for step in steps:
            if step['kind'] != 'model':
                continue
            phase = step['id']
            prompt = _json(directory / f'{phase}.prompt.json')
            outputs = _array(_json(directory / f'{phase}.output.json').get('results'))
            step['messages'] = [
                {'role': msg['role'], 'content': msg['content']}
                for msg in _array(prompt.get('messages'))
                if isinstance(msg, dict) and msg.get('role') in ('system', 'user', 'assistant')
                and isinstance(msg.get('content'), str)
            ]
            raw = _object(outputs[0]).get('raw') if outputs else None
            step['rawOutput'] = raw if isinstance(raw, str) else None
    searches = []
    for trace in _array(result.get('trace')):
        query = _text(_object(trace).get('query'), 300)
        if query:
            counts = _object(trace.get('counts'))
            search = {'query': query, 'counts': {name: n for name in COUNTS if (n := _count(counts.get(name))) is not None}}
            identity = _object(trace.get('identity'))
            ann = _object(identity.get('ann'))
            if identity.get('cached_candidates') is not True:
                parts = [_number(ann.get(field)) for field in ('encode_seconds', 'ann_seconds', 'mapping_seconds')]
                if all(part is not None for part in parts):
                    search['denseSeconds'] = sum(parts)
            searches.append(search)
    completed_queries = {row['query'] for row in searches}
    for step in steps:
        if step['stage'] == 'recall' and step.get('counts') and step.get('query') and step['query'] not in completed_queries:
            searches.append({'query': step['query'], 'counts': step['counts']})
    return {
        **item,
        'before': before,
        'after': _state(result.get('state')),
        'normalization': _strings(_object(result.get('state')).get('normalization_notes'), limit=260),
        'steps': steps,
        'searches': searches,
        'retrievalSteps': retrieval_steps(events, result),
        'searchCount': _count(result.get('searches')),
        'toolCount': _count(result.get('tool_calls')),
        'decision': _decision(result.get('decision')),
        'answerMode': _text(result.get('answer_mode'), 50),
        'wallSeconds': _number(meta.get('wall_seconds')),
        'runtimeSeconds': _number(result.get('seconds', meta.get('runtime_seconds'))),
        'committed': True if accepted else _flag(meta.get('task_state_committed')),
        'published': True if accepted else _flag(meta.get('published')),
    }
