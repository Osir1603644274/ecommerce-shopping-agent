import type { PurchaseHistory } from './lib/searchAgentView'
import { statuses } from './lib/orders'

function money(minor: number, currency: string) {
  return new Intl.NumberFormat('zh-CN', { style: 'currency', currency }).format(minor / 100)
}

export function PurchaseHistoryResult({ purchase }: { purchase?: PurchaseHistory }) {
  if (!purchase) return null
  // The order service writes UTC LocalDateTime values without an offset.
  const paidAt = /Z$|[+-]\d\d:\d\d$/.test(purchase.paidAt) ? purchase.paidAt : purchase.paidAt + 'Z'
  return <div className="sa-v2-purchase-result">
    <section aria-label="过往订单">
      <header><h3>过往订单</h3><span>{statuses[purchase.status]}</span></header>
      <p>订单号　{purchase.orderNo}</p>
      <p>支付时间　{new Date(paidAt).toLocaleString('zh-CN', {hour12: false})}</p>
      {purchase.items.map(item => <p key={item.itemId}>{item.title} × {item.quantity}</p>)}
      <p>订单实付　<strong>{money(purchase.payableMinor, purchase.currency)}</strong></p>
    </section>
    {purchase.cards.map(card => <section aria-label="商品卡片" key={card.itemId}>
      <header><h3>商品卡片</h3><span>商品编号 {card.itemId}</span></header>
      <h4>{card.title}</h4>
      {card.status === 'active' ? <>
        <p>查询时报价　<strong>{card.priceMinor != null && card.currency ? money(card.priceMinor, card.currency) : '待核对'}</strong>
          {card.available != null && <span>　·　库存 {card.available} 件</span>}</p>
        <small>核对时间　{new Date(purchase.checkedAt).toLocaleString('zh-CN', {hour12: false})}</small>
      </> : <p>{card.status === 'delisted' ? '商品已下架' : '暂时无法核对商品报价'}</p>}
    </section>)}
  </div>
}
