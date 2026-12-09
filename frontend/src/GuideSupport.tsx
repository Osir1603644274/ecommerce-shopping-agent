import { useEffect, useState } from 'react'
import { api, errorMessage } from './lib/api'
import { parseOrder } from './lib/orders'
import { useOrders } from './hooks/useOrders'
import { CustomerAfterSales } from './CustomerAfterSales'
import type { ComponentProps } from 'react'

type Answer = { orderId: string; answer: string; citations: { id: string; title: string; text: string }[] }
type Details = Pick<ComponentProps<typeof CustomerAfterSales>, 'order' | 'balance' | 'received'>

export function GuideSupport({ csrf, question, productIds, onExpired, onClose }: {
  csrf: string; question: string; productIds: string[]; onExpired: () => void; onClose: () => void
}) {
  const orders = useOrders(csrf, false, '', csrf, onExpired)
  const [id, setId] = useState(''), [error, setError] = useState('')
  const [result, setResult] = useState<{ policy: Answer; details: Details } | null>(null)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    if (!id) return
    const controller = new AbortController()
    const options = { signal: controller.signal, headers: { 'X-CSRF-Token': csrf } }
    setResult(null); setError('')
    Promise.all([
      api('/workspace/support/orders/' + encodeURIComponent(id) + '/handoff', {
        ...options, method: 'POST', body: JSON.stringify({ question }),
      }),
      api('/workspace/orders/' + encodeURIComponent(id) + '/after-sales', options),
    ]).then(([answer, data]) => {
      const policy = answer as Answer
      const record = data as { order: unknown; balance: Details['balance']; fulfillment?: { status: string } }
      const order = parseOrder(record.order)
      if (order.id !== id || policy.orderId !== id || !Array.isArray(record.balance) || !Array.isArray(policy.citations))
        throw new Error('订单或售后资料不匹配')
      if (!controller.signal.aborted) setResult({ policy, details: { order, balance: record.balance, received: record.fulfillment?.status === 'RECEIVED' } })
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)) })
    return () => controller.abort()
  }, [id, csrf, question, retry])
  const matches = (order: typeof orders.orders[number]) => order.items.some(item => productIds.includes(String(item.itemId)))
  const sorted = [...orders.orders].sort((a, b) => Number(matches(b)) - Number(matches(a)))
  return <section className="support-case" aria-label="导购转售后客服">
    <h3>售后客服</h3><p>你的问题：{question}</p>
    <label>选择要咨询的订单 <select value={id} onChange={e => { setResult(null); setId(e.target.value) }}>
      <option value="">请选择订单</option>
      {sorted.map(o => <option key={o.id} value={o.id}>{o.orderNo} · {o.items.map(i => i.titleSnapshot).join('、')}{matches(o) ? ' · 本轮推荐' : ''}</option>)}
    </select></label>
    {orders.hasMore && <button type="button" onClick={orders.loadMore}>查看更多订单</button>}
    {orders.error && <p role="alert">{orders.error} <button onClick={orders.refresh}>重试查询订单</button></p>}
    {orders.loaded && !orders.error && !sorted.length && <p>当前账号还没有订单。</p>}
    {id && !result && !error && <p role="status">正在核对订单和退货条款…</p>}
    {error && <p role="alert">{error} <button onClick={() => setRetry(n => n + 1)}>重试</button></p>}
    {result && id === result.policy.orderId && <>
      <p className="support-answer">{result.policy.answer}</p>
      <details><summary>条款依据 · MCP</summary>{result.policy.citations.map(c => <p key={c.id}>{c.title} · {c.text}</p>)}</details>
      <CustomerAfterSales key={id} {...result.details} csrf={csrf} fromGuide />
    </>}
    <button type="button" className="text-button" onClick={onClose}>返回导购</button>
  </section>
}
