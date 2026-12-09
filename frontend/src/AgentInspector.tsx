import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowRight, ChevronDown, Workflow } from 'lucide-react'
import { api, errorMessage } from './lib/api'
import './AgentInspector.css'
import { createPortal } from 'react-dom'
import { MemoryRead, ModelExchange, planningState } from './ModelExchange'
import { RetrievalTimings, type RetrievalStep } from './RetrievalTimings'

type Field = 'category' | 'brand' | 'compatibility' | 'budget' | 'condition'
type Value = string | { [key: string]: string | string[] | number | null } | null
type State = {
  query: string | null
  constraints: Partial<Record<Field, Value>> | null
  revision: number | null
  references: string[] | null
  shownCount: number | null
  evidenceCount: number | null
  pendingClarification: 'compatibility.model' | null
}
type Decision = { action: string; searchQuery: string | null; productIds: string[]; readContext?: string }
type Step = {
  id: string; kind: 'model' | 'tool' | 'span' | 'event'; stage: string
  status?: string | null; seconds?: number | null; queueSeconds?: number | null
  model?: string | null; engine?: string | null; quantization?: string | null
  inputTokens?: number | null; outputTokens?: number | null; firstTokenSeconds?: number | null
  tokensPerSecond?: number | null; cachedPromptTokens?: number | null
  query?: string | null; productIds?: string[]; productCount?: number | null; message?: string | null
  messages?: { role: 'system' | 'user' | 'assistant'; content: string }[]
  rawOutput?: string | null
  previousAction?: string | null; deviceBrand?: string | null
  stateQuery?: string | null; counts?: Record<string, number>
  readContext?: { scope: string; ordinals: number[]; requests: string[]; preferences: string[]; budget: Record<string, number> }
  validation?: { status: string | null; attempt: number | null; message: string | null } | null
  decision?: Decision | null
  proposal?: { empty?: boolean; query: string | null; newTopic: boolean | null; changes: { field: Field; op: string | null; value: Value; source: string | null }[] } | null
}
type TurnItem = { jobId: string; user: string | null; number: number | null; acceptedAt: string | null; status: string | null }
type TurnList = { turns: TurnItem[]; nextOffset: number | null }
type Turn = Omit<TurnItem, 'number'> & {
  retrievalSteps?: RetrievalStep[]
  before: State | null; after: State | null; normalization: string[]; steps: Step[]
  searches: { query: string; counts: Record<string, number>; denseSeconds?: number }[]; searchCount: number | null
  toolCount: number | null; decision: Decision | null; answerMode: string | null
  wallSeconds: number | null; runtimeSeconds: number | null; committed: boolean | null; published: boolean | null
}

const fields: Record<Field, string> = { category: '商品品类', brand: '商品品牌', compatibility: '适配设备', budget: '预算', condition: '商品新旧' }
const actions: Record<string, string> = { answer: '回答', clarify: '追问', search: '搜索商品', read_products: '读取商品' }
const answerModes: Record<string, string> = { model: '模型回答', verified_card_summary: '卡片摘要', cards_only: '商品卡片',
  phone_compare: '基于机型证据推荐', phone_insufficient: '可比证据不足', phone_unavailable: '机型资料暂不可用',
  purchase_history: '过往订单与商品卡片', compared_offers: '已核对原款与替代商品报价',
  comparison_incomplete: '已读取原款，替代商品核验未完成',
  extractive_fallback: '依据已有证据', transaction_guidance: '交易指引',
  direct_reply: '直接回答', deadline_extractive: '时限内按商品证据回答',
  deadline_cards: '时限内返回已核对结果', deadline_notice: '达到本轮时限', verified_empty_summary: '候选核验结果',
  quote_unavailable: '报价暂未核验完成' }
const statuses: Record<string, string> = { complete: '完成', completed: '完成', running: '执行中', accepted: '已接收',
  failed: '失败', cancelled: '已取消', superseded: '已被替代', interrupted: '中断' }
const stages: Record<string, string> = {
  user_input: '用户输入', context_build: '上下文构建',
  action_allowed: '动作校验通过', direct_reply: '规则直接回复',
  jd_search_phones: '搜索京东手机 · MCP', jd_get_phone: '读取京东手机规格 · MCP',
  load_skill: '加载手机选购指南', get_phone_knowledge: '批量查询手机 Wiki · MCP', phone_compare: '比较机型证据',
  checkpoint_reused: '复用已完成步骤', checkpoint_resumed: '从检查点恢复', checkpoint_paused: '任务已暂停',
  checkpoint_publication_recovered: '恢复已提交的回答',
  phone_knowledge_failed: '手机资料读取失败', phone_comparison_failed: '机型比较未通过核验', skill_load_failed: '选购指南加载失败',
  update_plan: '需求更新与行动规划（合并调用）', update: '需求与状态更新', plan: '行动规划', evaluate: '证据评估',
  recall: '商品召回', colbert: 'ColBERT 粗排', ce: '交叉编码精排', din: '个性化排序', read_products: '读取指定商品',
  purchase_history: '查询过往订单', purchase_product: '按订单商品编号核价',
  refresh_previous_quotes: '复核已有候选报价', catalog_read: '读取商品目录', commerce_quote: '核对商品报价',
  task_state_commit: '提交共享状态', publish_result: '发布回答', decision_replanned: '重新规划',
  listing_cards: '返回商品卡片', listing_summary: '根据已核对卡片生成摘要', extractive_fallback: '按已有证据生成备用回答', transaction_guidance: '生成交易指引',
  compatibility_model_required: '等待适配型号', new_topic_search: '按更新后的目标执行检索', compatibility_search: '按适配需求执行检索',
  catalog_scope: '全库按字段召回', shown_scope: '筛选上轮展示商品',
  filter_search: '按更新后的筛选条件查找', revised_query_search: '按改写后的 Query 检索', candidate_pool_reused: '复用上次召回的融合候选',
  time_budget_fallback: '按时限结束当前阶段', deadline_reached: '达到本轮时限', recall_route_failed: '一条召回路线未完成',
  evidence_decision: '搜后证据评估与行动', evidence_evaluation_fallback: '按已核验结果回答',
}
const countLabels: Record<string, string> = { bm25: 'BM25', dpr: 'DPR', union: '合并候选', conflicts: '条件冲突',
  eligible_deduplicated: '筛选去重', colbert: '进入精排', rrf_shortlist: '融合候选进入精排', catalog_shortlist: '目录候选进入精排', shown_shortlist: '已展示候选进入精排', final: '最终展示' }
const currency = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY', minimumFractionDigits: 0 })
const formatSeconds = (seconds?: number | null) => seconds == null ? '未记录' : `${seconds.toFixed(2)} 秒`
const showQuery = (query?: string | null) => query == null ? '未记录' : query || '空查询'
const showClarification = (state: State | null) => state == null ? '未记录'
  : state.pendingClarification === 'compatibility.model' ? '等待适配型号' : '无'

function formatValue(field: Field, value?: Value) {
  if (field === 'condition') return value === 'new' ? '仅全新' : value === 'used' ? '仅二手' : '不限'
  if (typeof value === 'string') return value || '空'
  if (value == null) return '无'
  if (field === 'compatibility') return [value.brand, value.model].filter(Boolean).join(' · ') || '无'
  if (field === 'brand') return [
    Array.isArray(value.include) && value.include.length ? value.include.join('、') : '',
    Array.isArray(value.exclude) && value.exclude.length ? '排除 ' + value.exclude.join('、') : '',
  ].filter(Boolean).join(' · ') || '不限'
  return (Object.entries({ min_cents: '至少', max_cents: '最多', target_cents: '约' })
    .filter(([key]) => key in value)
    .map(([key, label]) => typeof value[key] === 'number' ? `${label} ${currency.format(value[key] / 100)}` : `清除${label}`)
    .join(' · ')) || '不限'
}

function StateDiff({ turn }: { turn: Turn }) {
  const before = turn.before?.constraints, after = turn.after?.constraints
  const compared = before != null && after != null
  const visible = (Object.keys(fields) as Field[]).filter(field => before?.[field] != null || after?.[field] != null)
  const afterTitle = turn.committed === true ? '更新后' : '本轮计算结果'
  return <section className="agent-trace-section" aria-label="需求与状态更新">
    <h3>需求与状态更新</h3>
    {visible.length > 0 ? <div className="agent-state-diff" role="list" aria-label="需求变化">
      {visible.map(field => {
        const old = before?.[field], next = after?.[field]
        const effect = !compared ? '待对照' : JSON.stringify(old) === JSON.stringify(next) ? '保留'
          : old == null ? '新增' : next == null ? '移除' : '修改'
        return <div className="agent-state-row" role="listitem" key={field}>
          <div className="agent-state-label"><strong>{fields[field]}</strong><span>{effect}</span></div>
          <div className="agent-state-values">
            <div><small>更新前</small>{before != null ? formatValue(field, old) : '未记录'}</div>
            <ArrowRight size={13} aria-hidden="true" />
            <div><small>{afterTitle}</small>{after != null ? formatValue(field, next) : '未记录'}</div>
          </div>
        </div>
      })}
    </div> : <p className="agent-trace-muted">{compared ? '本轮前后均无品类、品牌、适配设备或预算条件。' : '这轮的需求字段未记录。'}</p>}
    <dl className="agent-state-meta">
      <div><dt>状态版本</dt><dd>{turn.before?.revision ?? '未记录'} → {turn.after?.revision ?? '未记录'}</dd></div>
      <div><dt>已展示商品</dt><dd>{turn.before?.shownCount ?? '未记录'} → {turn.after?.shownCount ?? '未记录'}</dd></div>
      <div><dt>证据商品</dt><dd>{turn.before?.evidenceCount ?? '未记录'} → {turn.after?.evidenceCount ?? '未记录'}</dd></div>
      <div className="agent-clarification-state"><dt>澄清状态</dt><dd>{showClarification(turn.before)} → {showClarification(turn.after)}</dd></div>
      <div><dt>引用商品</dt><dd>{turn.before?.references?.join('、') || (turn.before?.references ? '无' : '未记录')} → {turn.after?.references?.join('、') || (turn.after?.references ? '无' : '未记录')}</dd></div>
    </dl>
    {turn.normalization.length > 0 && <ul className="agent-trace-notes">{turn.normalization.map((note, i) => <li key={i}>{note}</li>)}</ul>}
  </section>
}

function StepDetail({ step }: { step: Step }) {
  const metrics = [
    ['模型', step.model], ['引擎', step.engine], ['量化', step.quantization],
    ['首 token', step.firstTokenSeconds == null ? null : formatSeconds(step.firstTokenSeconds)],
    ['生成速度', step.tokensPerSecond == null ? null : `${step.tokensPerSecond.toFixed(1)} token/s`],
    ['输入 token', step.inputTokens], ['输出 token', step.outputTokens], ['命中缓存的提示 token', step.cachedPromptTokens],
    ['排队耗时', step.queueSeconds == null ? null : formatSeconds(step.queueSeconds)],
  ].filter(([, value]) => value != null)
  return <div className="agent-step-detail">
    {step.readContext && <>
      <p><strong>送入评估的商品</strong>　{step.readContext.ordinals.map(n => `第 ${n} 款`).join('、')}</p>
      {step.readContext.requests.map((s,i) => <p key={i}><strong>沿用的用户原话</strong>　{s}</p>)}
      {step.readContext.preferences.length > 0 && <p><strong>已记偏好</strong>　{step.readContext.preferences.join('、')}</p>}
      {Object.entries(step.readContext.budget).map(([k,v]) => <p key={k}>预算{({ min: '下限', max: '上限', target: '目标' } as Record<string,string>)[k] ?? k}　{v} 元</p>)}
    </>}
    {step.proposal?.query != null && <p><strong>模型拟改写</strong> {showQuery(step.proposal.query)}</p>}
    {step.proposal?.newTopic === true && <p>模型提出切换购物目标</p>}
    {step.proposal?.changes.map((change, i) => <div className="agent-step-change" key={i}>
      <strong>拟{change.op === 'remove' ? '移除' : '更新'}{fields[change.field]}</strong>
      {change.op !== 'remove' && <span>{formatValue(change.field, change.value)}</span>}
      {change.source && <small>原话「{change.source}」</small>}
    </div>)}
    {step.decision?.searchQuery && <p><strong>{step.kind === 'model' ? '模型拟检索' : '决定检索'}</strong> {step.decision.searchQuery}</p>}
    {step.query != null && <p><strong>工具收到的查询</strong> {showQuery(step.query)}</p>}
    {(step.productIds ?? step.decision?.productIds)?.length ? <p><strong>商品编号</strong> {(step.productIds ?? step.decision?.productIds)?.join('、')}</p> : null}
    {metrics.length > 0 && <dl className="agent-step-metrics">
      {metrics.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>}
  </div>
}

const fallbackLabels: Record<string, string> = {
  planning_queue: '规划排队达到时限', supplemental_search: '剩余时间不足，跳过补充检索',
  search: '本次检索达到时限', commerce_service: '交易报价服务暂不可用',
}

function timelineSteps(steps: Step[]) {
  const notes = new Map<string, string[]>()
  const merged = new Set<string>()
  for (const [i, event] of steps.entries()) {
    if (event.stage !== 'time_budget_fallback' || !event.message) continue
    const reason = event.message
    let owner: Step | undefined
    if (reason === 'commerce_quote' || reason === 'commerce_service') {
      // Quote spans are emitted at completion, after the timeout or service event.
      let next = i + 1
      while (steps[next]?.stage === 'time_budget_fallback') next++
      if (['commerce_quote', 'refresh_previous_quotes'].includes(steps[next]?.stage)) owner = steps[next]
      else if (['commerce_quote', 'refresh_previous_quotes'].includes(steps[i - 1]?.stage)) owner = steps[i - 1]
    } else {
      // Phase rows are emitted at start. Stay within this invocation on repeated searches.
      let prev = i - 1
      while (prev >= 0 && steps[prev].stage === 'recall_route_failed') prev--
      if (steps[prev]?.stage === reason) owner = steps[prev]
    }
    if (owner) {
      notes.set(owner.id, [...(notes.get(owner.id) ?? []), reason])
      merged.add(event.id)
    }
  }
  return steps.filter(step => !merged.has(step.id))
    .map(step => ({ step, reasons: notes.get(step.id) ?? [] }))
}

type RecordedStep = ReturnType<typeof timelineSteps>[number]

function loopSteps(steps: Step[]) {
  const nodes: (RecordedStep & { children: RecordedStep[] })[] = []
  let search: typeof nodes[number] | undefined
  for (const row of timelineSteps(steps)) {
    if (search && ['catalog_read', 'ce', 'colbert', 'din'].includes(row.step.stage)
      && (!row.step.query || row.step.query === search.step.query)) {
      search.children.push(row)
      continue
    }
    const node = { ...row, children: [] }
    nodes.push(node)
    if (['recall', 'candidate_pool_reused', 'catalog_scope', 'shown_scope'].includes(node.step.stage)) search = node
    else if (node.step.kind === 'model' || node.step.stage === 'action_allowed') search = undefined
  }
  return nodes
}

function SearchDetails({ turn, step }: { turn: Turn; step: Step }) {
  const timings = turn.retrievalSteps?.filter(row => row.query === step.query)
  const search = turn.searches.find(row => row.query === step.query && row.counts.union != null)
  return <>
    {search && <p>{Object.entries(search.counts).map(([key, n]) =>
      (key === 'dpr' ? '向量召回' : countLabels[key] ?? key) + ' ' + n + ' 件'
      + (key === 'dpr' && search.denseSeconds != null ? '（' + formatSeconds(search.denseSeconds) + '）' : '')
    ).join(' · ')}</p>}
    <RetrievalTimings steps={timings} chronological />
  </>
}

function stageDuration(step: Step, running: boolean) {
  if (step.seconds != null) return step.seconds < 1 ? Math.round(step.seconds * 1000) + ' ms' : formatSeconds(step.seconds)
  if (running && step.status === 'running') return '计时中'
  return '耗时未记录'
}

function AgentLoop({ turn, running, dock }: { turn: Turn; running: boolean; dock: HTMLDivElement | null }) {
  const [selected, setSelected] = useState<string | null>(null)
  const [views, setViews] = useState<('input' | 'output')[]>([])
  const panel = useRef<HTMLDivElement>(null)
  const scrollTo = useRef<string | null>(null)
  const memorySelected = selected === 'short_memory'
  useEffect(() => {
    const body = panel.current
    if (!body) return
    const block = scrollTo.current && body.querySelector<HTMLElement>(`[data-view="${scrollTo.current}"]`)
    body.scrollTop = block ? body.scrollTop + block.getBoundingClientRect().top - body.getBoundingClientRect().top : 0
    scrollTo.current = null
  }, [selected, views])
  let modelCalls = 0
  const firstModel = turn.steps.find(step => step.kind === 'model')
  const steps = [...turn.steps]
  if (firstModel && (firstModel.messages?.length || firstModel.inputTokens != null ||
    (running && firstModel.status === 'running'))) {
    steps.splice(steps.indexOf(firstModel), 0, { id: 'context_build', kind: 'event', stage: 'context_build' })
  }
  if (turn.user) steps.unshift({ id: 'user_input', kind: 'event', stage: 'user_input' })
  let previousModel: Step | undefined
  let replan = false
  const nodes = loopSteps(steps).map(({ step, reasons, children }) => {
    const action = step.decision?.action
    const actionLabel = action && (actions[action] ?? action)
    let role = '调度', title = stages[step.stage] ?? step.stage
    let detail = step.message || '', tone = 'system'
    let callReason = ''
    if (step.stage === 'user_input') {
      role = '用户'
      detail = turn.user ?? ''
    } else if (step.stage === 'context_build') {
      role = '程序'
      detail = '组装首次模型输入'
    } else if (step.kind === 'model') {
      if (previousModel) {
        if (previousModel.stage === step.stage && previousModel.validation?.status === 'rejected') callReason = '校验重试'
        else if (replan) callReason = '动作校验未通过，重新规划'
        else if (step.stage === 'phone_compare') callReason = '结合选购指南和机型资料判断推荐依据'
        else if (step.stage === 'evaluate') callReason = '根据工具结果继续判断'
        else if (step.stage === 'plan' && previousModel.stage === 'update') callReason = '按更新后的需求规划动作'
        else callReason = '调用原因未记录'
      }
      previousModel = step
      replan = false
      role = `模型 · 第 ${++modelCalls} 次`
      tone = 'model'
      detail = step.decision?.searchQuery || step.proposal?.query || ''
      if (step.decision?.readContext === 'cheaper') detail = '读完后查找报价更低的同类商品'
      if (step.stage === 'update_plan') {
        title = '需求更新与行动规划'
        detail = [actionLabel && '拟' + actionLabel, detail].filter(Boolean).join(' · ')
      } else if (actionLabel) {
        title = '拟' + actionLabel
      }
    } else if (step.stage === 'decision_replanned') {
      replan = true
      tone = 'attention'
      if (actionLabel) title = '拦下' + actionLabel + '，重新规划'
      if (detail.includes('没有非空商品检索词')) detail = '缺少检索词'
    } else if (step.stage === 'action_allowed') {
      role = '程序校验'
      title = actionLabel ? '允许' + actionLabel : title
    } else if (step.stage === 'checkpoint_resumed') {
      detail = step.message === 'process_restart' ? '进程重启后恢复' : '用户继续任务'
    } else if (step.kind === 'tool' || ['load_skill', 'get_phone_knowledge', 'jd_search_phones', 'jd_get_phone', 'catalog_scope', 'shown_scope', 'commerce_quote', 'refresh_previous_quotes', 'purchase_history', 'purchase_product'].includes(step.stage)) {
      role = '工具'
      tone = 'tool'
      detail = step.query || (step.productCount != null ? `${step.productCount} 件商品` : '')
    } else if (step.stage === 'publish_result') {
      role = '输出'
      detail = answerModes[turn.answerMode ?? ''] || ''
    } else if (step.stage === 'evidence_decision' && actionLabel) {
      detail = '决定' + actionLabel
    } else if (step.stage === 'listing_cards' && step.productCount != null) {
      detail = `${step.productCount} 件商品`
    }
    if (step.stage === 'time_budget_fallback') title = fallbackLabels[step.message ?? ''] ?? stages[step.message ?? ''] ?? title
    const status = step.validation?.status === 'rejected' ? '校验未通过'
      : reasons.includes('commerce_service') ? '报价服务暂不可用'
      : reasons.length ? '达到时限' : statuses[step.status ?? ''] || (running && ['model', 'tool', 'span'].includes(step.kind) ? '等待结果' : '')
    const warning = step.validation?.status === 'rejected' || reasons.length > 0
      || ['failed', 'cancelled', 'interrupted'].includes(step.status ?? '')
      || ['time_budget_fallback', 'deadline_reached', 'recall_route_failed'].includes(step.stage)
    return { id: step.id, role, title, detail, status, step, reasons, children, callReason, tone: warning ? 'attention' : tone }
  })
  if (!nodes.length) return <p className="agent-trace-muted">{running ? '等待第一条调度记录…' : '这轮的执行步骤未记录。'}</p>
  const index = Math.max(0, nodes.findIndex(n => n.id === selected))
  const read = nodes.findIndex(n => n.step.stage === 'context_build' && !!planningState(firstModel?.messages))
  const write = turn.committed === true ? nodes.findIndex(n => n.step.stage === 'task_state_commit' && !['failed','interrupted','running'].includes(n.step.status ?? '')) : -1
  const memoryAt = read >= 0 ? read : write
  const current = nodes[index]
  const step = current?.step
  const origin = step?.stage === 'decision_replanned' ? nodes.slice(0, index).reverse().find(n => n.step.kind === 'model')?.step : undefined
  function toggleView(id: string, view: 'input' | 'output') {
    const open = current.id === id ? views : []
    const closing = open.includes(view)
    scrollTo.current = closing ? null : view
    setSelected(id)
    setViews(closing ? open.filter(item => item !== view) : [...open, view])
  }
  const evidence = current && step && <section className="agent-loop-evidence" aria-label="节点依据">
    <h4>{current.title}</h4>
    {step.stage === 'user_input' && <p>{turn.user}</p>}
    {step.stage === 'context_build' && <ModelExchange messages={firstModel?.messages} view="input" running={running} />}
    {current.callReason && <p>再次调用原因　{current.callReason}</p>}
    {origin?.decision && <p>模型提出的动作　<code>{origin.decision.action}</code></p>}
    {(origin ?? step).proposal?.empty && <p>模型提交的需求变更　<code>{'update = {}'}</code>（沿用原需求）</p>}
    {step.stateQuery != null && <p>校验时的检索词　<code>state.query = {JSON.stringify(step.stateQuery)}</code></p>}
    {step.message && <p>{step.stage === 'decision_replanned' ? '拦截原因' : step.stage === 'action_allowed' ? '通过的检查' : '调度记录'}　{step.message}</p>}
    {step.kind === 'model' && step.decision && <p>模型提出的动作　<code>{step.decision.action}</code></p>}
    {step.validation?.status && <p>输出校验　{step.validation.status === 'accepted' ? '通过' : step.validation.message || '未通过'}</p>}
    {step.validation?.attempt != null && <p>第 {step.validation.attempt} 次尝试</p>}
    {step.previousAction && <p>原计划　{actions[step.previousAction] ?? step.previousAction}</p>}
    {step.deviceBrand && <p>适配设备　{step.deviceBrand}</p>}
    <StepDetail step={step} />
    {current.children.map(({ step: child, reasons }) => <details key={child.id}>
      <summary>{stages[child.stage]} · {reasons.length ? '达到时限' : statuses[child.status ?? ''] ?? '已记录'}
        {' · ' + stageDuration(child, running)}</summary>
      {child.productCount != null && <p>{child.productCount} 件商品</p>}
      {child.message && <p>{child.message}</p>}
      <StepDetail step={child} />
    </details>)}
    {['recall', 'candidate_pool_reused', 'catalog_scope', 'shown_scope'].includes(step.stage) && <SearchDetails turn={turn} step={step} />}
    {step.counts && Object.entries(step.counts).map(([k,v]) => <p key={k}>{k === 'dpr' ? '向量召回' : countLabels[k] ?? k}　{v} 件</p>)}
    {step.productCount != null && <p>{step.stage === 'commerce_quote' ? '请求核价' : '本步记录'}　{step.productCount} 件商品</p>}
    {current.reasons.length > 0 && <p>调度结果　{current.status}</p>}
    {step.status && <p>执行记录　{statuses[step.status] ?? step.status}{step.seconds != null && ' · ' + formatSeconds(step.seconds)}</p>}
    {step.stage === 'publish_result' && turn.answerMode && <p>回答方式　{answerModes[turn.answerMode] ?? turn.answerMode}</p>}
  </section>
  return <>
    <div className="agent-flow-canvas">
    <ol className="agent-loop" data-memory={memoryAt >= 0 || undefined} aria-label="按执行顺序排列的节点">
      {nodes.map((node, index) => {
        const connects = read >= 0 && write > read && index >= read && index <= write
        return <li key={node.id} data-tone={node.tone} data-stage={node.step.stage}>
        {node.callReason && <span className="loop-call-reason">{node.callReason}</span>}
        {connects && <span aria-hidden="true" className={'memory-rail ' + (index === read ? 'start' : index === write ? 'end' : '')} />}
        {index === write && <span className="memory-link write">写回</span>}
        {index === read && <span className="memory-link read">读取</span>}
        {index === memoryAt && <button type="button" className="loop-memory" aria-pressed={memorySelected}
          onClick={() => { setViews([]); setSelected('short_memory') }}>
          <strong>短期记忆</strong><small>{read >= 0 ? '轮初状态' : '轮末状态'}</small>
        </button>}
        {index > 0 && <ArrowDown className="agent-loop-arrow" size={15} aria-hidden="true" />}
        <button type="button" className="agent-loop-node" aria-pressed={!memorySelected && current.id === node.id}
          onClick={() => { if (current.id !== node.id) setViews([]); setSelected(node.id); panel.current?.scrollTo(0, 0) }}>
        <small>{node.role}</small>
        <strong>{node.title}</strong>
        {node.detail && <span className="agent-loop-detail" title={node.detail}>{node.detail}</span>}
        {node.status && (node.tone === 'attention' || !node.detail) && <span>{node.status}</span>}
        <ChevronDown className="loop-expand" size={13} aria-hidden="true" />
        {!['user_input','context_build'].includes(node.step.stage) && <time className="loop-duration">{stageDuration(node.step, running)}</time>}
        </button>
        {node.step.kind === 'model' && <div className="loop-io-links">
          <button type="button" aria-expanded={current.id === node.id && views.includes('input')} onClick={() => toggleView(node.id, 'input')}>Input</button>
          <button type="button" aria-expanded={current.id === node.id && views.includes('output')} onClick={() => toggleView(node.id, 'output')}>Output</button>
        </div>}
      </li>})}
    </ol>
    </div>
  {dock && createPortal(<div className="trace-dock-body" ref={panel}>
    {memorySelected ? <section className="agent-loop-evidence">
      <h4>短期记忆</h4>
      {read >= 0 && <section><strong>轮初读取</strong>
        {turn.before?.shownCount != null && <p>轮初已展示商品　{turn.before.shownCount} 件</p>}
        <MemoryRead messages={firstModel?.messages} /></section>}
      {write >= 0 && <section><strong>轮末写回</strong><p>查询词　{showQuery(turn.after?.query)}</p>
        {turn.after?.constraints && (Object.keys(turn.after.constraints) as Field[]).map(field =>
          <p key={field}>{fields[field]}　{formatValue(field, turn.after?.constraints?.[field])}</p>)}
        <p>已展示商品　{turn.before?.shownCount ?? '未记录'} → {turn.after?.shownCount ?? '未记录'}</p></section>}
    </section> : <>
    <small>{current.role}{!['user_input','context_build'].includes(step.stage) && ' · ' + stageDuration(step, running)}</small>
    {evidence}
    {step.kind === 'model' && <div className="trace-dock-io">
      {(['input', 'output'] as const).map(view => <section key={view} data-view={view}>
        <button type="button" aria-expanded={views.includes(view)} onClick={() => toggleView(step.id, view)}>
          {view === 'input' ? 'Input' : 'Output'} <ChevronDown size={15} />
        </button>
        {views.includes(view) && <ModelExchange messages={step.messages} output={step.rawOutput} view={view} running={running} />}
      </section>)}
    </div>}
    </>}
  </div>, dock)}
  </>
}

function TurnView({ turn, running, dock }: { turn: Turn; running: boolean; dock: HTMLDivElement | null }) {
  const models = turn.steps.filter(step => step.kind === 'model').length
  const commitStatus = turn.committed === true ? '状态已提交' : turn.committed === false ? '状态未提交' : '提交状态未记录'
  const publishStatus = turn.published === true ? '回答已发布' : turn.published === false ? '回答未发布' : '发布状态未记录'
  return <>
    {!running && <div className="agent-turn-metrics" aria-label="本轮指标">
      <div><span>{turn.wallSeconds != null ? '本轮总耗时' : '运行耗时'}</span><strong>{formatSeconds(turn.wallSeconds ?? turn.runtimeSeconds)}</strong></div>
      <div><span>记录的模型阶段</span><strong>{turn.steps.length ? models : '未记录'}</strong></div>
      <div><span>检索次数</span><strong>{turn.searchCount ?? '未记录'}</strong></div>
      <div><span>工具调用</span><strong>{turn.toolCount ?? '未记录'}</strong></div>
    </div>}
    <section className="agent-trace-section" aria-label="行动规划与执行">
      <h3>本轮 Agent Loop</h3>
      {turn.user || turn.steps.length > 0 ? <>
        <AgentLoop key={turn.jobId} turn={turn} running={running} dock={dock} />
      </> : <p className="agent-trace-muted">{running ? '等待第一条调度记录…' : '这轮的执行步骤未记录。'}</p>}
      {!running && <div className="agent-turn-outcome">
        <strong>{turn.decision ? `最终动作 · ${actions[turn.decision.action]}` : statuses[turn.status ?? ''] || '最终动作未记录'}</strong>
        <span>{[answerModes[turn.answerMode ?? ''], commitStatus, publishStatus].filter(Boolean).join(' · ')}</span>
      </div>}
    </section>
    {!running && <details key={turn.jobId} className="agent-trace-section agent-update-summary">
      <summary>需求更新与查询改写</summary>
      <div className="agent-user-input"><small>用户原话</small><p>{turn.user ?? '未记录'}</p></div>
      <div className="agent-query-pair">
        <div><small>更新前查询</small><code>{showQuery(turn.before?.query)}</code></div>
        <div><small>{turn.committed === true ? '提交后的查询' : '本轮计算的查询'}</small><code>{showQuery(turn.after?.query)}</code></div>
      </div>
      <h4>实际执行的查询</h4>
      {turn.searches.length > 0 ? <ol className="agent-searches">{turn.searches.map((search, i) => <li key={i}>
        <code>{search.query}</code><div>{Object.entries(search.counts).map(([key, count]) => <span key={key}>{countLabels[key]} {count}</span>)}</div>
      </li>)}</ol> : <p className="agent-trace-muted">{turn.searchCount === 0 ? '本轮未检索。' : '这轮没有可读的检索记录。'}</p>}
      <StateDiff turn={turn} />
    </details>}
  </>
}

export function AgentInspector({ dock, taskId, jobId, csrf, running, traceRevision }: {
  dock: HTMLDivElement | null; taskId: string; jobId: string; csrf: string; running: boolean; traceRevision: number
}) {
  const disclosure = useRef<HTMLDetailsElement>(null)
  const [opened, setOpened] = useState(false)
  const [turns, setTurns] = useState<TurnItem[]>([])
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [page, setPage] = useState(0)
  const [job, setJob] = useState(jobId)
  const [detail, setDetail] = useState<{turn: Turn; live: boolean} | null>(null)
  const [listError, setListError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [loadingList, setLoadingList] = useState(false)
  const [revision, setRevision] = useState(0)
  const refreshTrace = useRef<(() => void) | null>(null)
  const live = running && job === jobId
  const path = '/search-agent-v2/diagnostics/agent/' + encodeURIComponent(taskId)

  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    setLoadingList(true)
    setListError('')
    api(`${path}?offset=${page}`, { signal: controller.signal, headers: { 'X-CSRF-Token': csrf } }).then(value => {
      if (controller.signal.aborted) return
      const result = value as TurnList
      setTurns(previous => page === 0 ? result.turns : [...new Map([...previous, ...result.turns].map(row => [row.jobId, row])).values()])
      setNextOffset(result.nextOffset)
    }).catch(error => {
      if (!controller.signal.aborted) setListError(errorMessage(error))
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingList(false)
    })
    return () => controller.abort()
  }, [opened, path, csrf, page, revision, running])

  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    setDetailError('')
    let busy = false
    let dirty = false
    async function refresh() {
      dirty = true
      if (busy) return
      busy = true
      while (dirty && !controller.signal.aborted) {
        dirty = false
        try {
          const value = await api(`${path}/${encodeURIComponent(job)}?model_io=true`, {
            signal: controller.signal, headers: { 'X-CSRF-Token': csrf },
          })
          if (!controller.signal.aborted) { setDetail({turn: value as Turn, live}); setDetailError('') }
        } catch (error) {
          if (!controller.signal.aborted) setDetailError(errorMessage(error))
        }
      }
      busy = false
    }
    refreshTrace.current = refresh
    void refresh()
    return () => { controller.abort(); refreshTrace.current = null }
  }, [opened, path, csrf, job, revision, live])

  useEffect(() => {
    if (live && traceRevision > 0) refreshTrace.current?.()
  }, [live, traceRevision])

  return <details ref={disclosure} className="agent-inspector" data-live={live} onToggle={event => setOpened(event.currentTarget.open)}>
    <summary><Workflow size={15} /> 查看 Agent 过程</summary>
    {opened && dock && createPortal(<header className="trace-dock-heading">
      <strong>节点详情</strong>
      <button type="button" onClick={() => { if (disclosure.current) { disclosure.current.open = false; disclosure.current.querySelector('summary')?.focus() } }}>收起过程</button>
    </header>, dock)}
    {opened && <div className="agent-inspector-content">
      <div className="agent-inspector-control">
        <label>对话轮次<select value={job} onChange={event => { setJob(event.target.value); setDetailError('') }}>
          {!turns.some(row => row.jobId === job) && <option value={job}>当前轮</option>}
          {turns.map(row => <option key={row.jobId} value={row.jobId}>
            {row.number == null ? row.jobId === jobId ? '当前轮' : '历史轮次' : `第 ${row.number} 轮`}
            {' · '}{row.user?.replace(/\s+/g, ' ').slice(0, 46) || '原话未记录'}
          </option>)}
        </select></label>
        {nextOffset != null && <button type="button" disabled={loadingList} onClick={() => setPage(nextOffset)}>载入更早轮次</button>}
      </div>
      {listError && <p role="alert" className="agent-warning">轮次读取失败 · {listError}</p>}
      {detailError && <p role="alert" className="agent-warning">记录读取失败 · {detailError}</p>}
      {(listError || detailError) && <button type="button" className="agent-trace-retry" onClick={() => { setDetail(null); setRevision(value => value + 1) }}>重新读取</button>}
      {detail?.turn.jobId === job ? <TurnView turn={detail.turn} running={detail.live} dock={dock} /> : !detailError && <p role="status" className="agent-trace-muted">正在读取本轮记录…</p>}
    </div>}
  </details>
}
