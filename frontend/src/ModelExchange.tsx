import { LogIn, LogOut } from 'lucide-react'

type Data = null | string | number | boolean | Data[] | { [key: string]: Data }
type Fields = { [key: string]: Data }
type Message = { role: 'system' | 'user' | 'assistant'; content: string }

const names: Record<string, string> = {
  user: '本轮原话', state: '会话状态', update: '需求更新', decision: '行动规划', action: '动作',
  query: '查询词', constraints: '筛选条件', category: '品类', condition: '新旧要求', brand: '品牌',
  include: '包含', exclude: '排除', compatibility: '适配设备', model: '型号', budget: '预算（分）',
  min_cents: '下限（分）', max_cents: '上限（分）', target_cents: '目标（分）', budget_yuan: '预算（元）',
  min: '下限', max: '上限', target: '目标', explicit_amounts_cents: '明确金额（分）',
  explicit_budget_bounds: '本轮预算边界', requested_ordinals: '指定展示序号', requested_product_ids: '指定商品编号',
  history: '历史对话', shown: '已展示商品编号', references: '引用的商品', pending_clarification: '待澄清项',
  active_preferences: '本轮偏好', account_preferences: '账号偏好', history_summary: '历史摘要',
  compressed_turns: '已压缩轮数', recent_archived_requests: '已归档的需求', evidence: '商品资料',
  display_index: '展示序号', title: '名称', id: '商品编号', categories: '分类', price_source: '价格来源',
  match_status: '条件匹配', match_reasons: '匹配依据', purchase_available: '可购买', demo_price_yuan: '演示价格（元）',
  changes: '变更项', field: '字段', op: '操作', value: '值', source_text: '用户原话', new_topic: '切换话题',
  reason: '依据', text: '回复正文', search_query: '搜索词', product_ids: '商品编号', citations: '引用', quote: '引用原文',
  completed_tool: '已执行工具', remaining_searches: '剩余检索次数', remaining_tools: '剩余工具次数',
  searches: '已检索', verified_candidate_count: '已核验候选数', comparison_target: '比较目标数',
  analyze_results: '分析结果', role: '身份', content: '内容', read_context: '本次读取用途',
  requirements: '沿用的要求', focus_quote: '关联的用户原话', user_requests: '相关用户消息', quotes: '逐款标题引文',
}
const roles = { system: '系统指令', user: '用户', assistant: '助手' }
const enums: Record<string, Record<string, string>> = {
  read_context: { product: '介绍或比较指定商品', requirements: '结合前文要求作答', continue: '读完后继续规划', cheaper: '读取后查找更便宜的同类商品' },
  action: { search: '搜索商品', read_products: '读取商品', answer: '回答', clarify: '追问' },
  match_status: { match: '匹配', conflict: '冲突', unknown: '待确认' },
  price_source: { commerce_unavailable: '报价不可用' }, condition: { new: '全新', used: '二手' },
  role: roles, field: names,
}
function object(value: Data): value is Fields {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}
function entries(value: Fields) {
  return Object.entries(value).filter(([, v]) => v != null && v !== '' && (typeof v !== 'object' || Object.keys(v).length > 0))
}
function FieldsView({ data }: { data: Fields }) {
  const rows = entries(data)
  return rows.length ? <dl className="model-fields">{rows.map(([key, val]) => <div key={key}>
    <dt>{names[key] ?? key}</dt><dd><Value name={key} value={val} /></dd>
  </div>)}</dl> : <span className="agent-trace-muted">无记录项</span>
}
function Value({ name, value }: { name: string; value: Data }) {
  if (name === 'history' && Array.isArray(value)) return <details><summary>{value.length} 条消息</summary>
    <ol className="model-history">{value.map((row, i) => <li key={i}>{object(row)
      ? <><b>{roles[row.role as Message['role']] ?? '消息'}</b><span>{String(row.content ?? '')}</span></>
      : <Value name="" value={row} />}</li>)}</ol></details>
  if (name === 'evidence' && object(value)) {
    const products = Object.entries(value).sort(([, a], [, b]) =>
      Number(object(a) && a.display_index || 0) - Number(object(b) && b.display_index || 0))
    return <details><summary>{products.length} 件商品</summary><div className="model-products">{products.map(([id, p]) =>
      <details key={id}><summary>{object(p) && p.display_index != null && <small>第 {String(p.display_index)} 款</small>}
        {object(p) ? String(p.title ?? id) : id}</summary><Value name="" value={p} /></details>)}</div></details>
  }
  if (Array.isArray(value)) return value.every(v => v == null || typeof v !== 'object')
    ? <span>{value.join('、') || '无'}</span>
    : <ol className="model-list">{value.map((v, i) => <li key={i}><Value name="" value={v} /></li>)}</ol>
  if (object(value)) return <FieldsView data={value} />
  if (typeof value === 'boolean') return <>{value ? '是' : '否'}</>
  return <>{enums[name]?.[String(value)] ?? String(value ?? '未记录')}</>
}

function decode(text: string): Data | undefined {
  try { return JSON.parse(text) as Data } catch { return undefined }
}

export function planningState(messages?: Message[]) {
  const content = messages?.find(message => message.role === 'user')?.content
  if (!content) return undefined
  const data = decode(content.split('\n本轮用户原话')[0])
  return data && object(data) && data.state && object(data.state) ? data.state : undefined
}

export function MemoryRead({ messages }: { messages?: Message[] }) {
  const state = planningState(messages)
  if (!state) return null
  const history = state.history
  return <>
    {Array.isArray(history) && !history.length && <p>本次读取的近期对话为 0 条。</p>}
    {entries(state).length > 0 && <FieldsView data={state} />}
  </>
}

function MessageView({ content }: { content: string }) {
  // The real planner message contains a JSON object followed by a separate line of user speech.
  const marker = '\n本轮用户原话'
  const split = content.indexOf(marker)
  const structured = decode(split < 0 ? content : content.slice(0, split))
  if (structured === undefined) return <div className="model-prose">{content}</div>
  const tail = split < 0 ? '' : content.slice(split + marker.length)
  const colon = tail.indexOf('：')
  const utterance = colon < 0 ? tail : tail.slice(colon + 1)
  const user = decode(utterance)
  if (!object(structured)) return <Value name="" value={structured} />
  const { state, evidence, ...other } = structured
  return <>
    {utterance && <div className="model-utterance"><small>本轮用户原话</small><p>{typeof user === 'string' ? user : utterance}</p></div>}
    {state && <section><h5>会话状态</h5><Value name="state" value={state} /></section>}
    {evidence && <section><h5>商品资料</h5><Value name="evidence" value={evidence} /></section>}
    {entries(other).length > 0 && <FieldsView data={other} />}
  </>
}

export function ModelExchange({ messages, output, view, running }: { messages?: Message[]; output?: string | null; view: 'input' | 'output'; running: boolean }) {
  return <div className="model-exchange">
    {view === 'input' && <section className="model-input"><h4><LogIn size={15} aria-hidden="true" />Model input</h4>
    {messages?.length ? messages.map((m, i) => m.role === 'system'
      ? <details className="model-instructions" key={i}><summary>系统指令</summary>
        <div className="model-prompt-body" role="region" aria-label="系统指令正文" tabIndex={0}>
          {m.content.split(/\r?\n/).filter(line => line.trim()).map((line, n) => <p key={n}>{line}</p>)}
        </div></details>
      : <div className="model-message" key={i}><h5>{m.role === 'assistant' ? '助手消息' : '用户消息'}</h5><MessageView content={m.content} /></div>)
      : <p>未记录输入原文。</p>}
      {!!messages?.length && <details className="model-original"><summary>Original messages</summary>
        {messages.map((m, i) => <div key={i}><small>{m.role}</small><pre>{m.content}</pre></div>)}
      </details>}
    </section>}
    {view === 'output' && <section className="model-output"><h4><LogOut size={15} aria-hidden="true" />Model output</h4>
      {output ? <pre className="model-output-raw"><code>{output}</code></pre>
        : <p>{output === '' ? '模型返回了空文本。' : running ? '等待输出记录…' : '未记录输出原文。'}</p>}
    </section>}
  </div>
}
