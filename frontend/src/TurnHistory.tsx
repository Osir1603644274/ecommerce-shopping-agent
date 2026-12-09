import { memo, useMemo, useState, type ReactNode } from 'react'
import { Check, Copy, ShoppingBag } from 'lucide-react'
import { MessageBody } from './DeferredMessageBody'
import { PurchaseHistoryResult } from './PurchaseHistoryResult'
import type { GuideMessage, Product, Result, V2Selection } from './lib/searchAgentView'

type Batch = { index: number; jobId: string; products: Product[] }

function ArchivedBatch({ count, children }: { count: number; children: () => ReactNode }) {
  const [open, setOpen] = useState(false)
  return <details className="sa-v2-history-cards" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>查看当时找到的 {count} 件相关商品</summary>
    {open && children()}
  </details>
}

type Props = {
  history: GuideMessage[]
  batches?: Batch[]
  taskId?: string
  jobId?: string | null
  status?: string
  result?: Result | null
  commerceEnabled?: boolean
  archivedPrices?: boolean
  blocked: boolean
  pending: boolean
  conversationId?: string
  onSelect: (selection: V2Selection) => Promise<unknown>
  onError: (message: string) => void
}

export const TurnHistory = memo(function TurnHistory({
  history, batches, taskId, jobId, status, result, commerceEnabled, archivedPrices,
  blocked, pending, conversationId, onSelect, onError,
}: Props) {
  const products = result?.products ?? []
  const [copied, setCopied] = useState(-1)
  const byMessage = useMemo(() => {
    const index = new Map<number, Batch[]>()
    for (const batch of batches ?? []) {
      const existing = index.get(batch.index)
      if (existing) existing.push(batch)
      else index.set(batch.index, [batch])
    }
    return index
  }, [batches])
  async function copy(content: string, index: number) {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(index)
      setTimeout(() => setCopied(-1), 1800)
    } catch {
      onError('复制失败，请选中文字复制。')
    }
  }
  const productList = (cards: Product[], sourceJob: string, historical = false) => (
    <section className="sa-v2-candidates" aria-label="候选商品">
      <div className="sa-v2-candidates-heading">
        <ShoppingBag size={16} />
        <span>{historical ? '当时找到' : '为你找到'} {cards.length} 件相关商品</span>
        <small>{cards[0]?.price_source === 'jd_phone_dataset' ? '京东手机库 · 历史采集价' :
          historical || archivedPrices ? '当时报价 · 购买时重新核验' : '本地演示价'}</small>
      </div>
      <div className="sa-v2-products">
        {cards.map((p, i) => (
          <article key={p.id}>
            <div className="sa-v2-product-head">
              <span className="sa-v2-product-number">{p.display_index ?? i + 1}</span>
              <span className={'sa-v2-badge ' + p.match_status}>
                {p.match_status === 'match'
                  ? '已知条件匹配'
                  : p.match_status === 'conflict'
                    ? '与当前条件冲突'
                    : '部分信息待确认'}
              </span>
            </div>
            <h3>{p.title}</h3>
            <p className="sa-v2-product-meta">
              {p.brand || '品牌未注明'}
              {p.categories.at(-1) ? ' · ' + p.categories.at(-1) : ''}
            </p>
            <div className="sa-v2-product-bottom">
              <strong>
                {p.price_cents == null
                  ? '报价待确认'
                  : '¥' +
                    (p.price_cents / 100).toLocaleString('zh-CN', {
                      minimumFractionDigits: 2,
                      maximumFractionDigits: 2,
                    })}
              </strong>
              {p.price_source !== 'jd_phone_dataset' && <button
                className="button secondary"
                disabled={
                  !commerceEnabled ||
                  blocked ||
                  status === 'running' ||
                  pending ||
                  (!historical && (status !== 'completed' || !p.commerce?.purchasable)) ||
                  p.match_status === 'conflict' ||
                  !jobId ||
                  !conversationId
                }
                onClick={() => {
                  if (taskId && jobId && conversationId)
                    void onSelect({
                      taskId: taskId,
                      jobId: sourceJob,
                      historical,
                      docid: p.id,
                      quantity: 1,
                      conversationId,
                    })
                }}
              >
                {historical ? '查看最新报价并购买' : '选择并购买'}
              </button>}
            </div>
            {p.match_reasons.length > 0 && (
              <p className="sa-v2-product-reason">{p.match_reasons.join('；')}</p>
            )}
            {p.commerce?.reason && <p className="sa-v2-product-reason">{p.commerce.reason}</p>}
            {p.price_source === 'jd_phone_dataset' && !!p.wiki_sources?.length && (
              <details className="sa-v2-wiki">
                <summary>推荐依据与来源 · {p.wiki_sources.length}</summary>
                {p.wiki_sources.map((ref, i) => (
                  <p key={i}>
                    <strong>{ref.name} · {ref.value}</strong><br />
                    {ref.conditions && <>{ref.conditions}<br /></>}
                    {/^https?:\/\//i.test(ref.source_url) && <a href={ref.source_url} target="_blank" rel="noopener noreferrer">
                      {({ official_spec: '官方规格', press_spec: '媒体资料', manufacturer_claim: '厂商宣传',
                          independent_test: '第三方实测' } as Record<string, string>)[ref.authority] ?? '资料来源'} ↗
                    </a>}　{ref.checked_on}
                  </p>
                ))}
              </details>
            )}
            <details className="sa-v2-source">
              <summary>商品资料</summary>
              <small>{p.id}</small>
              <p>{p.categories.join(' / ')}</p>
              {p.price_source === 'jd_phone_dataset' ? <>
                {p.shop && <p>{p.shop}</p>}
                {Object.entries(p.specs ?? {}).map(([name, value]) => <p key={name}>{name} · {value}</p>)}
              </> : <p>标题来自历史商品资料，未注明的参数仍待确认。</p>}
            </details>
          </article>
        ))}
      </div>
    </section>
  )
  return <>
    {history.map((m, i) => (
      <article key={i} className={'sa-v2-message ' + m.role}>
        {m.content && <div className="sa-v2-message-body">
          <MessageBody text={m.content} />
        </div>}
        {m.role === 'assistant' && (
          <>
            <PurchaseHistoryResult purchase={m.purchase ?? (m.jobId === jobId ? (status === 'completed' ? result?.purchase : undefined) : undefined)} />
            <div className="sa-v2-message-tools">
              {m.content && <button
                className="icon-button"
                aria-label="复制回答"
                title="复制回答"
                onClick={() => void copy(m.content, i)}
              >
                {copied === i ? <Check size={15} /> : <Copy size={15} />}
              </button>}
              {i === history.length - 1 && result && (
                <span>{result.seconds.toFixed(1)} 秒</span>
              )}
            </div>
            {i === history.length - 1 && status === 'completed' && jobId && products.length > 0
              ? productList(products, jobId)
              : byMessage.get(i)?.map(batch =>
                <ArchivedBatch key={batch.jobId} count={batch.products.length}>
                  {() => productList(batch.products, batch.jobId, true)}
                </ArchivedBatch>)}
          </>
        )}
      </article>
    ))}
  </>
})
