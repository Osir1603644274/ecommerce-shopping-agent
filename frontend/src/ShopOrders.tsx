import { useState } from 'react'
import { ArrowRight, ReceiptText, RefreshCw, ShoppingBag } from 'lucide-react'
import { Detail, OrderCard } from './OrderDetails'
import { statuses } from './lib/orders'
import type { Order, Session, StatusFilter } from './lib/orders'
import { useOrders } from './hooks/useOrders'
import { OrderAfterSales } from './OrderAfterSales'

export function Orders({
  session,
  onLogin,
  onExpired,
  onPay,
  onAfterSale,
}: {
  session: Session | null
  onLogin: () => void
  onExpired: () => void
  onPay: (id: string) => void
  onAfterSale: (path: string, body: object) => void
}) {
  const [status, setStatus] = useState<StatusFilter>('')
  const [detail, setDetail] = useState<Order | null>(null)
  const orders = useOrders(
    session?.username ?? null,
    false,
    status,
    session?.csrfToken ?? null,
    onExpired,
  )
  if (!session)
    return (
      <div className="shop-empty">
        <ReceiptText size={36} />
        <h2>每一笔选择，都在这里</h2>
        <p>登录后查看自己的订单与支付状态。</p>
        <button className="button primary" onClick={onLogin}>
          登录查看订单
        </button>
      </div>
    )
  return (
    <section className="shop-orders">
      <div className="shop-section-heading">
        <div>
          <div className="eyebrow">YOUR ORDERS</div>
          <h1>我的订单</h1>
        </div>
        <button className="button secondary" onClick={orders.refresh} disabled={orders.loading}>
          <RefreshCw size={16} />
          刷新
        </button>
      </div>
      <div className="shop-filter">
        <label htmlFor="order-status">订单状态</label>
        <select
          id="order-status"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value as StatusFilter)
            setDetail(null)
          }}
        >
          <option value="">全部订单</option>
          {Object.entries(statuses).map(([key, name]) => (
            <option key={key} value={key}>
              {name}
            </option>
          ))}
        </select>
      </div>
      {orders.error && (
        <p role="alert" className="shop-error">
          {orders.error}
        </p>
      )}
      {orders.orders.map((order) => (
        <div key={order.id}>
          <OrderCard order={order} onDetail={setDetail} />
          {order.status === 'PENDING_PAYMENT' && (
            <button className="button primary pay-from-order" onClick={() => onPay(order.id)}>
              去支付 <ArrowRight size={16} />
            </button>
          )}
        </div>
      ))}
      {orders.loaded && !orders.orders.length && (
        <div className="shop-empty">
          <ShoppingBag size={36} />
          <h2>这里还没有订单</h2>
          <p>从导购里选一件喜欢的商品吧。</p>
        </div>
      )}
      {orders.loading && <p role="status">正在读取订单…</p>}
      {(orders.hasMore || orders.error) && (
        <button className="button secondary" disabled={orders.loading} onClick={orders.loadMore}>
          {orders.error ? '重试' : '加载更多订单'}
        </button>
      )}
      {detail && (
        <Detail
          selected={detail}
          demo={false}
          csrf={session.csrfToken}
          onClose={() => setDetail(null)}
          onExpired={onExpired}
          afterSales={<OrderAfterSales id={detail.id} csrf={session.csrfToken} onPreview={onAfterSale} />}
        />
      )}
    </section>
  )
}

