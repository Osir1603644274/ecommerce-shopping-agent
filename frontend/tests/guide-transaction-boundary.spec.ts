import { expect, test } from '@playwright/test'
import type { Checkout } from '../src/lib/workspace'

// All API paths terminate in this fixture, including unexpected requests.
for (const [action, confirm, success] of [
  ['create_payment', '确认发起支付', '支付单已创建'],
  ['create_refund', '确认申请退款', '退款申请已创建'],
] as const) {
  test(action + ' requires consent and keeps an uncertain transaction read-only', async ({ page }) => {
    const confirmationId = 'cfm-fixture-' + action
    const proposal = { action, confirmationId, expiresAt: '2099-01-01T00:00:00Z',
      preview: { title: '隔离测试', payableMinor: 100 } }
    let current: Checkout = { proposal, pending: false, outcome: null }
    const confirms: unknown[] = [], queries: unknown[] = [], unexpected: string[] = []
    await page.route('**/api/**', async route => {
      const req = route.request()
      const path = new URL(req.url()).pathname.replace(/^\/api\/(browser|commerce-demo)/, '')
      const reply = (json: object, status = 200) => route.fulfill({ json, status })
      if (path === '/transactions/confirm') {
        confirms.push(req.postDataJSON())
        current = { proposal, pending: true, outcome: { status: 'unknown' } }
        return route.abort('failed')
      }
      if (path === '/transactions/reconcile') {
        queries.push(req.postDataJSON())
        if (queries.length === 1) return reply({ detail: '模拟服务不可用' }, 503)
        current = { proposal, pending: false, outcome: { result: { id: 'receipt-fixture', orderId: 'order-fixture' } } }
        return reply(current)
      }
      if (req.method() !== 'GET') unexpected.push(req.method() + ' ' + path)
      if (path === '/me') return reply({ authenticated: true, username: 'fixture', csrfToken: 'fixture-csrf' })
      if (path === '/capability') return reply({ enabled: true, paymentSimulationEnabled: false })
      if (path === '/workspace') return reply({ messages: [], cards: [], selection: null, checkout: null })
      if (path === '/transactions/current') return reply({ checkout: current })
      if (path === '/workspace/favorites') return reply({ products: [] })
      if (path === '/search-agent-v2/state') return reply({ status: 'idle', result: null, events: [], commerceEnabled: true })
      if (path === '/search-agent-v2/conversations') return reply({ conversations: [] })
      if (path === '/search-agent-v2/replays') return reply({ cases: [] })
      if (path === '/search-agent-v2/model-readiness') return reply({ ready: true, status: 'ready' })
      return reply({}, 404)
    })
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    await page.goto('/#guide')
    await button('打开商品与交易').click()
    await expect(button(confirm)).toBeEnabled()
    expect(confirms).toEqual([])
    await button(confirm).dblclick()
    await expect(page.getByText('结果尚未确认，请先回查，勿重复下单。', { exact: true })).toBeVisible()
    await expect(button(confirm)).toBeDisabled()
    await button('回查结果').click()
    await expect(button('回查结果')).toBeEnabled()
    await expect(button(confirm)).toBeDisabled()
    await button('回查结果').click()
    await expect(page.getByText(success, { exact: true })).toBeVisible()
    await expect(button(confirm)).toHaveCount(0)
    expect(confirms).toEqual([{ confirmationId }])
    expect(queries).toEqual([{ confirmationId }, { confirmationId }])
    expect(unexpected).toEqual([])
  })
}
