import axios from 'axios'
import { describe, expect, it, vi, afterEach, beforeAll, afterAll } from 'vitest'
import { api, browserBusinessPath } from './api'
import { previewTabOrder, submitTabOrder } from './tabOrder'
import type { Checkout } from './workspace'
// Node's Request requires an origin when testing the browser's relative URLs.
beforeAll(() => { axios.defaults.baseURL = 'http://localhost' })
afterAll(() => { delete axios.defaults.baseURL })
afterEach(() => vi.unstubAllGlobals())
describe('Java browser boundary', () => {
  it.each(['/login','/me','/orders/page?size=20','/transactions/confirm','/transactions/reconcile','/workspace/benefits/1/purchase','/workspace/support/cases/abc','/backend-traces/j-abc'])('routes business %s to Java', path => expect(browserBusinessPath(path)).toBe(true))
  it.each(['/workspace','/search-agent-v2/turn','/workspace/support/orders/abc/conversation','/backend-traces/old-ticket','/workspace/conversations'])('keeps Agent/view %s in Python', path => expect(browserBusinessPath(path)).toBe(false))
  it('sends one confirmed request with cookies and CSRF, without client recovery loops', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({pending:true,outcome:{status:'unknown'}}), {status:200}))
    vi.stubGlobal('fetch',fetch)
    await api('/transactions/confirm', {method:'POST',headers:{'X-CSRF-Token':'csrf'},body:JSON.stringify({confirmationId:'cfm-original'})})
    expect(fetch).toHaveBeenCalledTimes(1)
    const request: Request = fetch.mock.calls[0][0]
    expect(new URL(request.url).pathname).toBe('/api/browser/transactions/confirm')
    expect(request.credentials).toBe('same-origin')
    expect(request.cache).toBe('no-store')
    expect(request.headers.get('X-CSRF-Token')).toBe('csrf')
    expect(await request.json()).toEqual({confirmationId:'cfm-original'})
    expect(request.headers.has('Authorization')).toBe(false)
  })

  it.each(['omit', 'include'] as const)('honors the optional %s credentials mode', async credentials => {
    const fetch = vi.fn().mockResolvedValue(Response.json({}))
    vi.stubGlobal('fetch', fetch)
    await api('/me', { credentials })
    expect(fetch.mock.calls[0][0].credentials).toBe(credentials)
  })

  it('keeps session-expired and rate-limit details for the UI', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ detail: 'authentication expired' }, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 429, headers: { 'Retry-After': '12' } }))
    vi.stubGlobal('fetch', fetch)
    await expect(api('/me')).rejects.toMatchObject({ status: 401, code: 'authentication expired' })
    await expect(api('/orders/page')).rejects.toMatchObject({ status: 429, retryAfter: 12 })
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('reports request timeouts separately from caller cancellation', async () => {
    const fetch = vi.fn((request: Request) => new Promise<Response>((_, reject) => {
      request.signal.throwIfAborted()
      request.signal.addEventListener('abort', () => reject(request.signal.reason), { once: true })
    }))
    vi.stubGlobal('fetch', fetch)
    await expect(api('/me', { timeoutMs: 1000 })).rejects.toThrow('请求超时')
    const controller = new AbortController()
    controller.abort()
    await expect(api('/me', { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' })
  })
})

describe('ordinary order preview', () => {
  it('rejects a preview that belongs to a different selected product', async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({
      preview: { itemId: '2', quantity: 1, unitPriceMinor: 100, payableMinor: 100 },
    }))
    vi.stubGlobal('fetch', fetch)
    await expect(previewTabOrder({ productId: '1', quantity: 1 }, { method: 'POST' }))
      .rejects.toThrow('商品预览与请求不一致')
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(new URL(fetch.mock.calls[0][0].url).pathname).toBe('/api/browser/orders/preview')
  })

  it('rejects an expired first confirmation before submitting the order', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    const checkout: Checkout = {
      proposal: { action: 'create_order', confirmationId: 'cfm-web-expired', expiresAt: '2000-01-01T00:00:00Z',
        preview: { itemId: '1', quantity: 1, unitPriceMinor: 100, payableMinor: 100 } },
      pending: false, outcome: null,
    }
    await expect(submitTabOrder(checkout, { method: 'POST' })).rejects.toMatchObject({ status: 409 })
    expect(fetch).not.toHaveBeenCalled()
    expect(checkout.pending).toBe(false)
  })
})
