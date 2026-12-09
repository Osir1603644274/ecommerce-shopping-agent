/** Search view contracts and pure labels; no requests or state mutations. */
export type Product = {
  id: string
  title: string
  brand: string
  categories: string[]
  price_cents: number | null
  price_source?: string
  wiki_sources?: { id: string; name: string; field: string; value: string; source_url: string;
                   checked_on: string; conditions: string; authority: string }[]
  specs?: Record<string, string>
  shop?: string
  commerce?: { product_id: string | null; purchasable: boolean; available?: number; reason: string }
  match_status: string
  match_reasons: string[]
  display_index?: number
}
export type PurchaseHistory = {
  orderNo: string
  paidAt: string
  payableMinor: number
  currency: string
  status: import('./orders').OrderStatus
  items: {itemId: string; title: string; quantity: number}[]
  checkedAt: string
  cards: {itemId: string; title: string; status: 'active' | 'delisted' | 'unverified';
    available?: number | null; priceMinor?: number | null; currency?: string | null}[]
}
export type GuideMessage = {role: string; content: string; jobId?: string; purchase?: PurchaseHistory}
export type Result = {
  answer_mode?: string
  purchase?: PurchaseHistory
  context_usage?: {stage: string; input: number; output: number | null; window: number; input_limit: number; compressed_turns: number} | null
  state: {
    query: string
    constraints: Record<string, unknown>
    history: GuideMessage[]
  }
  decision: { action: string; reason: string }
  products: Product[]
  trace: { query: string; counts: Record<string, number> }[]
  candidate_reuse?: { query: string; count: number } | null
  seconds: number
  runtime_profile?: string
}
export type Snapshot = {
  canPause?: boolean
  traceRevision?: number
  handoff?: { to: 'customer_support'; question: string; productIds: string[] }
  taskId: string
  jobId: string | null
  status: string
  message?: string
  error?: string
  notice?: string
  archivedPrices?: boolean
  draft?: string | null
  commerceEnabled?: boolean
  replayId: string | null
  events: {
    phase: string
    status: string
    seconds?: number
    modelLoads?: Record<string, number>
    workerPid?: number
  }[]
  result: Result | null
}
export type Replay = { id: string; query: string; history_count: number }
export type V2Selection = {
  taskId: string
  jobId: string
  docid: string
  quantity: number
  conversationId: string
  historical?: boolean
}
export type V2Action = { nonce: number; kind: 'reset' | 'activate'; taskId?: string; owner: string }
export type V2Conversation = { taskId: string; title: string; updatedAt: number; status: string }
export function requirements(value: Record<string, unknown>) {
  const budget = value.budget as
    { min_cents?: number; max_cents?: number; target_cents?: number } | undefined
  const brand = value.brand as { include?: string[]; exclude?: string[] } | undefined
  const compatibility = value.compatibility as { brand?: string; model?: string } | undefined
  const device = [compatibility?.brand, compatibility?.model].filter(Boolean).join(' · ')
  return [
    value.category ? String(value.category) : '',
    brand?.include?.length ? brand.include.join('、') : '',
    brand?.exclude?.length ? '排除 ' + brand.exclude.join('、') : '',
    device ? '适配' + device : '',
    value.condition === 'new' ? '仅全新' : value.condition === 'used' ? '仅二手' : '',
    budget?.min_cents != null ? '至少 ¥' + budget.min_cents / 100 : '',
    budget?.max_cents != null ? '不超过 ¥' + budget.max_cents / 100 : '',
    budget?.target_cents != null ? '约 ¥' + budget.target_cents / 100 : '',
  ].filter(Boolean)
}
export function phaseLabel(phase = '') {
  if (phase.includes('warmup')) return '正在预热本地模型'
  if (phase === 'queue') return '正在等待本地模型'
  if (phase.includes('update') || phase.includes('plan')) return '正在理解你的需求'
  if (phase.includes('recall')) return '正在查找合适的商品'
  if (phase === 'quote') return '正在核对商品报价'
  if (phase.includes('colbert') || phase.includes('ce') || phase.includes('din'))
    return '正在比较候选商品'
  if (phase.includes('evaluate')) return '正在整理回答'
  return '正在准备本地模型'
}

