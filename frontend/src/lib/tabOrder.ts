import { api, ApiError } from './api'
import { isProductId } from './identity'
import type { Checkout } from './workspace'

type Options = NonNullable<Parameters<typeof api>[1]>
export function isTabOrder(checkout?: Checkout | null): checkout is Checkout & { proposal: { confirmationId: `cfm-web-${string}` } } {
  return checkout?.proposal.action === 'create_order' && checkout.proposal.confirmationId.startsWith('cfm-web-')
}

export async function previewTabOrder(input: unknown, options: Options) {
  const item = input as { productId: string; quantity: number; userCouponId?: string }
  const quote = await api('/orders/preview', { ...options, body: JSON.stringify({
    itemType: 'PRODUCT', itemId: item.productId, quantity: item.quantity, userCouponId: item.userCouponId,
  }) }) as Checkout['proposal']
  if (!isProductId(quote.preview?.itemId) || String(quote.preview.itemId) !== String(item.productId) ||
      quote.preview.quantity !== item.quantity || !Number.isSafeInteger(quote.preview.unitPriceMinor) ||
      !Number.isSafeInteger(quote.preview.payableMinor)) throw new Error('商品预览与请求不一致')
  return { proposal: { ...quote, action: 'create_order' }, pending: false, outcome: null }
}

export async function submitTabOrder(checkout: Checkout, options: Options) {
  const { confirmationId, preview, expiresAt } = checkout.proposal
  if (!checkout.pending && Date.parse(expiresAt) <= Date.now()) throw new ApiError('预览已过期，请重新预览', 409)
  const headers = new Headers(options.headers)
  headers.set('Idempotency-Key', confirmationId)
  const request = { ...options, headers: Object.fromEntries(headers.entries()), timeoutMs: 5500,
    body: JSON.stringify({ itemType: 'PRODUCT', itemId: preview.itemId, quantity: preview.quantity,
      userCouponId: preview.userCouponId, expectedUnitPriceMinor: preview.unitPriceMinor,
      expectedPayableMinor: preview.payableMinor }) }
  let result: unknown
  try { result = await api('/orders/confirm', request) }
  catch (first) {
    if (first instanceof ApiError && first.status > 0 && first.status < 500) throw first
    try { result = await api('/orders/confirm', request) } catch { throw first }
  }
  return { ...checkout, pending: false, outcome: { result } }
}

export async function queryTabOrder(checkout: Checkout, options: Options) {
  const result = await api('/orders/by-idempotency-key/' + checkout.proposal.confirmationId, options)
  return { ...checkout, pending: false, outcome: { result } }
}
