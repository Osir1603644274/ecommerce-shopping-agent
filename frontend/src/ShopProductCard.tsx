import { Bookmark, Check, ShoppingBag, Smartphone } from 'lucide-react'
import { money } from './lib/orders'
import type { ProductCard } from './lib/workspace'

type CardProps = {
  product: ProductCard
  tabular?: boolean
  selected: boolean
  saved: boolean
  busy: boolean
  onSelect: () => void
  onSave: () => void
}

function ProductEvidence({ product }: { product: ProductCard }) {
  return (<> {product.evidence && <details className="product-evidence">
          <summary>推荐依据 · {product.evidence.length ? `${product.evidence.length} 条型号资料` : '资料待补充'}</summary>
          <p>{product.evidenceNotice}</p>
          {product.evidence.map(e => <div className="evidence-item" key={e.id}>
            <small>{e.field?.endsWith('_test') ? '实测记录' : '规格资料'} · {e.model}</small>
            <p>{e.text}</p>
            {e.conditions != null && <p>测试条件：{typeof e.conditions === 'string' ? e.conditions : JSON.stringify(e.conditions)}</p>}
            {e.software && <p>软件版本：{e.software}</p>}
            <small>适用版本：{e.region || '未记录'}</small>{' '}
            {/^(https?):\/\//.test(e.url) && <a href={e.url} target="_blank" rel="noopener noreferrer">查看资料来源 ↗</a>}
          </div>)}
        </details>} </>)
}

function ProductActions({ product, selected, saved, busy, onSelect, onSave }: CardProps) {
  return (<div className="shop-product-actions">
          <button className="button secondary small" disabled={busy} onClick={onSelect}>
            {selected ? <Check size={15} /> : null}
            {selected ? '已选择' : '查看商品'}
          </button>
          <button
            className={`icon-button ${saved ? 'saved' : ''}`}
            disabled={busy}
            aria-label={saved ? `取消收藏 ${product.title}` : `收藏 ${product.title}`}
            aria-pressed={saved}
            onClick={onSave}
          >
            <Bookmark size={18} />
          </button>
        </div>)
}

export function Card({
  product,
  tabular = false,
  selected,
  saved,
  busy,
  onSelect,
  onSave,
}: CardProps) {
  if (tabular) return (
    <tr className={selected ? 'chosen' : ''} data-product-id={product.id} data-purchasable={!!product.purchasable}>
      <td className="recommendation-product"><small>{product.brand || '商品'}</small><h3>{product.title}</h3>
        <ProductEvidence product={product} />
      </td>
      <td className="recommendation-price"><div className="shop-product-price">{product.priceMinor == null ? '价格待确认' : money(product.priceMinor, product.currency)}</div>
        {['local_simulated', 'synthetic'].includes(product.priceKind || '') && <small className="price-provenance">模拟参考价 · 非真实报价</small>}</td>
      <td className="recommendation-actions">        <ProductActions product={product} selected={selected} saved={saved} busy={busy} onSelect={onSelect} onSave={onSave} />
</td>
    </tr>
  )
  return (
    <article className={`shop-product ${selected ? 'chosen' : ''}`} data-product-id={product.id} data-purchasable={!!product.purchasable}>
      <div className="shop-product-art" aria-hidden="true">
        {product.category?.includes('手机') ? <Smartphone size={74} strokeWidth={1} /> : <ShoppingBag size={74} strokeWidth={1} />}
        <span>{product.brand || 'GOOD FIND'}</span>
      </div>
      <div className="shop-product-copy">
        <small>{product.brand || '精选商品'}</small>
        <h3>{product.title}</h3>
        <div className="shop-product-price">{product.priceMinor == null ? '价格待确认' : money(product.priceMinor, product.currency)}</div>
        {['local_simulated', 'synthetic'].includes(product.priceKind || '') && <small className="price-provenance">模拟参考价 · 非真实报价</small>}
        <ProductActions product={product} selected={selected} saved={saved} busy={busy} onSelect={onSelect} onSave={onSave} />
        <ProductEvidence product={product} />
      </div>
    </article>
  )
}

