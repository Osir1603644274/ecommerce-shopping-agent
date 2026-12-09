import {Modal} from './Auth'
import {useEffect, useState} from 'react'
import {Check, ChevronRight, Copy, FlaskConical, Headphones, LoaderCircle, ReceiptText, ShieldCheck, Smartphone} from 'lucide-react'
import {api, errorMessage, isSessionError} from './lib/api'
import {dateLabel, money, parseOrder, statuses} from './lib/orders'
import type {Order, OrderItem} from './lib/orders'
import './App.css'

function ProductIcon({ title }: { title: string }) {
  return (
    <span
      className={`product-icon ${title.includes('耳机') ? 'headphone' : ''}`}
      aria-hidden="true"
    >
      {title.includes('耳机') ? (
        <Headphones size={32} strokeWidth={1.35} />
      ) : (
        <Smartphone size={32} strokeWidth={1.35} />
      )}
    </span>
  )
}
function ItemRow({ item, currency }: { item: OrderItem; currency: string }) {
  return (
    <div className="item-row">
      <ProductIcon title={item.titleSnapshot} />
      <div className="item-content">
        <h3>{item.titleSnapshot}</h3>
        <p>
          商品 #{item.itemId} <span className="dot">·</span> 数量 × {item.quantity}
        </p>
      </div>
      <div className="item-price">
        <span>{money(item.subtotalMinor, currency)}</span>
        <small>单价 {money(item.unitPriceMinor, currency)}</small>
      </div>
    </div>
  )
}
export function OrderCard({ order, onDetail }: { order: Order; onDetail: (order: Order) => void }) {
  return (
    <article className="order-card" aria-label={`订单 ${order.orderNo}`}>
      <header className="order-card-header">
        <div className="order-meta">
          <span>{dateLabel(order.createdAt)}</span>
          <span className="order-number">订单号 {order.orderNo}</span>
        </div>
        <span className={`status-badge status-${order.status.toLowerCase()}`}>
          <i />
          {statuses[order.status]}
        </span>
      </header>
      <div className="order-items">
        {order.items.length ? (
          order.items.map((item) => <ItemRow key={item.id} item={item} currency={order.currency} />)
        ) : (
          <p className="muted empty-items">此订单暂无商品明细</p>
        )}
      </div>
      <footer className="order-card-footer">
        <p>
          共 {order.items.reduce((sum, item) => sum + item.quantity, 0)} 件商品
          <span className="total-label">
            {order.status === 'PENDING_PAYMENT' ? '应付' : '订单金额'}{' '}
            <strong>{money(order.payableMinor, order.currency)}</strong>
          </span>
        </p>
        <button className="button secondary small" onClick={() => onDetail(order)}>
          订单详情 <ChevronRight size={15} />
        </button>
      </footer>
    </article>
  )
}
export function Detail({
  selected,
  demo,
  csrf,
  onClose,
  onExpired,
  afterSales,
}: {
  selected: Order
  demo: boolean
  csrf: string | null
  onClose: () => void
  onExpired: () => void
  afterSales?: React.ReactNode
}) {
  const [order, setOrder] = useState<Order | null>(demo ? selected : null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (demo) return
    const controller = new AbortController()
    setOrder(null)
    setError('')
    api(`/orders/${encodeURIComponent(selected.id)}`, {
      signal: controller.signal,
      headers: { 'X-CSRF-Token': csrf ?? '' },
    })
      .then(parseOrder)
      .then((value) => {
        if (value.id !== selected.id) throw new Error('服务返回的订单不匹配')
        if (!controller.signal.aborted) setOrder(value)
      })
      .catch((caught) => {
        if (controller.signal.aborted) return
        if (isSessionError(caught)) onExpired()
        else setError(errorMessage(caught))
      })
    return () => controller.abort()
  }, [selected.id, demo, csrf, onExpired, revision])
  useEffect(() => {
    if (copied) {
      const timer = setTimeout(() => setCopied(false), 2000)
      return () => clearTimeout(timer)
    }
  }, [copied])
  return (
    <Modal label="订单详情" className="detail-dialog" onClose={onClose}>
      <div className="eyebrow">ORDER DETAILS</div>
      <h2>订单详情</h2>
      {demo && (
        <p className="demo-label">
          <FlaskConical size={15} /> 示例数据，不是真实交易
        </p>
      )}
      {!order && !error && (
        <div className="loading-state" role="status">
          <LoaderCircle className="spin" /> 正在核对最新订单状态…
        </div>
      )}
      {error && (
        <div className="error-box" role="alert">
          <p>{error}</p>
          <button className="button secondary" onClick={() => setRevision((value) => value + 1)}>
            重试详情
          </button>
        </div>
      )}
      {order && (
        <>
          <div className={`detail-status status-${order.status.toLowerCase()}`}>
            <ReceiptText size={24} />
            <div>
              <strong>{statuses[order.status]}</strong>
              <p>以订单服务返回的状态为准</p>
            </div>
          </div>
          <div className="detail-reference">
            <span>{order.orderNo}</span>
            <button
              className="icon-button"
              aria-label="复制订单号"
              onClick={() => {
                void navigator.clipboard
                  .writeText(order.orderNo)
                  .then(() => setCopied(true))
                  .catch(() => setError('复制失败，请手动选择订单号复制'))
              }}
            >
              {copied ? <Check size={17} /> : <Copy size={17} />}
            </button>
            <span role="status" className="muted">
              {copied ? '已复制' : ''}
            </span>
          </div>
          <div className="detail-items">
            {order.items.map((item) => (
              <ItemRow key={item.id} item={item} currency={order.currency} />
            ))}
          </div>
          <dl className="price-breakdown">
            <div>
              <dt>商品总额</dt>
              <dd>{money(order.totalMinor, order.currency)}</dd>
            </div>
            <div>
              <dt>优惠抵扣</dt>
              <dd>−{money(order.discountMinor, order.currency)}</dd>
            </div>
            <div className="payable">
              <dt>订单应付金额</dt>
              <dd>{money(order.payableMinor, order.currency)}</dd>
            </div>
          </dl>
          <dl className="detail-dates">
            <div>
              <dt>创建时间</dt>
              <dd>{dateLabel(order.createdAt)}</dd>
            </div>
            <div>
              <dt>支付时间</dt>
              <dd>{dateLabel(order.paidAt)}</dd>
            </div>
            <div>
              <dt>支付截止时间</dt>
              <dd>{dateLabel(order.expiresAt)}</dd>
            </div>
          </dl>
          {afterSales || <p className="detail-note">
            <ShieldCheck size={17} />
            此页面只读，不会发起支付、取消订单或退款。
          </p>}
        </>
      )}
    </Modal>
  )
}
