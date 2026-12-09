import { test, expect, type Page } from '@playwright/test'
import type { Checkout } from '../src/lib/workspace'

const proposal: Checkout['proposal'] = { action: 'create_order', confirmationId: 'cfm-recovery-fixture', expiresAt: '2099-01-01T00:00:00Z', preview: { title: '独立订单恢复测试', quantity: 1, payableMinor: 100 } }
const awaiting: Checkout = { proposal, pending: false, outcome: null }
const unknown: Checkout = { proposal, pending: true, outcome: { status: 'unknown' } }
const succeeded: Checkout = { proposal, pending: false, outcome: { result: { id: 'order-recovery-fixture', orderNo: 'fixture-001' } } }
async function fixture(page: Page, options: { initial?: Checkout; confirm?: Checkout | 'lost'; read?: Checkout | 'fail' | 'unauthorized' } = {}) {
  let current = options.initial ?? awaiting
  const writes: string[] = [], reads: number[] = [], bodies: unknown[] = []
  await page.route(/\/api\/(browser|commerce-demo)\//, async route => {
    const req = route.request(), path = new URL(req.url()).pathname.replace(/^\/api\/(browser|commerce-demo)/, '')
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value })
    if (path === '/me') return json({ authenticated: true, username: 'order-recovery-fixture', csrfToken: 'fixture-csrf' })
    if (path === '/capability') return json({ enabled: true, paymentSimulationEnabled: false })
    if (path === '/workspace') return json({ messages: [], cards: [], selection: null, checkout: null })
    if (path === '/transactions/current') return json({ checkout: current })
    if (path === '/workspace/favorites') return json({ products: [] })
    if (path === '/transactions/confirm') {
      writes.push(path); bodies.push(req.postDataJSON())
      if (options.confirm === 'lost') return route.abort('failed')
      current = options.confirm ?? succeeded
      return json(current)
    }
    if (path === '/transactions/reconcile') {
      reads.push(Date.now()); bodies.push(req.postDataJSON())
      if (options.read === 'fail') return json({ detail: 'unavailable' }, 503)
      if (options.read === 'unauthorized') return json({ detail: 'authentication expired' }, 401)
      current = options.read ?? succeeded
      return json(current)
    }
    if (path === '/search-agent-v2/state') return json({ status: 'idle', result: null, events: [], commerceEnabled: true })
    if (path === '/search-agent-v2/conversations') return json({ conversations: [] })
    if (path === '/search-agent-v2/replays') return json({ cases: [] })
    if (path === '/search-agent-v2/model-readiness') return json({ ready: true, status: 'ready' })
    return json({}, 404)
  })
  await page.goto('/#guide')
  if (options.read !== 'unauthorized') await page.getByRole('button', { name: '打开商品与交易', exact: true }).click()
  return { writes, reads, bodies, options }
}

test('first confirmation has only confirm; ordinary success does not query', async ({ page }) => {
  const f = await fixture(page)
  await expect(page.getByRole('button', { name: '确认下单', exact: true })).toBeEnabled()
  await expect(page.getByRole('button', { name: /刷新订单状态|回查结果/ })).toHaveCount(0)
  await page.getByRole('button', { name: '确认下单', exact: true }).dblclick()
  await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(1); expect(f.reads).toHaveLength(0)
})

test('unknown after server replay automatically queries the same confirmation and finds success', async ({ page }) => {
  const f = await fixture(page, { confirm: unknown })
  await page.getByRole('button', { name: '确认下单', exact: true }).click()
  await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(1); expect(f.reads).toHaveLength(1)
  expect(f.bodies).toEqual([{ confirmationId: proposal.confirmationId }, { confirmationId: proposal.confirmationId }])
  await expect(page.getByRole('button', { name: '确认下单', exact: true })).toHaveCount(0)
})

for (const read of [unknown, 'fail'] as const) test(`long waiting offers bounded queries and read-only manual refresh (${typeof read})`, async ({ page }) => {
  await page.clock.install()
  const f = await fixture(page, { confirm: unknown, read })
  await page.getByRole('button', { name: '确认下单', exact: true }).click()
  await expect.poll(() => f.reads.length).toBe(1)
  await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toHaveCount(0)
  await page.clock.runFor(7000)
  await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toHaveCount(0)
  await page.clock.runFor(2000)
  await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toBeVisible()
  await page.clock.runFor(40000)
  expect(f.reads).toHaveLength(4)
  await page.clock.runFor(40000)
  expect(f.reads).toHaveLength(4)
  f.options.read = succeeded
  await page.getByRole('button', { name: '刷新订单状态', exact: true }).click()
  await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(1); expect(f.reads).toHaveLength(5)
  await page.clock.runFor(40000)
  expect(f.reads).toHaveLength(5)
})

test('lost confirmation response and an awaiting snapshot never enable a second submit', async ({ page }) => {
  const f = await fixture(page, { confirm: 'lost', read: awaiting })
  await page.getByRole('button', { name: '确认下单', exact: true }).click()
  await expect.poll(() => f.reads.length).toBe(1)
  await expect(page.getByRole('button', { name: '确认下单', exact: true })).toHaveCount(0)
  await expect(page.getByText('正在确认订单状态，请稍候。', { exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(1)
})

test('restored unknown checkout resumes reads without confirming', async ({ page }) => {
  const f = await fixture(page, { initial: unknown })
  await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(0); expect(f.reads).toHaveLength(1)
})

test('authentication expiry stops recovery and prompts login', async ({ page }) => {
  const f = await fixture(page, { initial: unknown, read: 'unauthorized' })
  await expect(page.getByRole('dialog', { name: '登录账户', exact: true })).toBeVisible()
  expect(f.writes).toHaveLength(0); expect(f.reads).toHaveLength(1)
})

test('leaving the app stops scheduled recovery', async ({ page }) => {
  const f = await fixture(page, { initial: unknown, read: unknown })
  await expect.poll(() => f.reads.length).toBe(1)
  await page.goto('about:blank')
  await page.waitForTimeout(2500)
  expect(f.reads).toHaveLength(1); expect(f.writes).toHaveLength(0)
})

test('payment confirmation retains its existing read button', async ({ page }) => {
  await fixture(page, { initial: { ...awaiting, proposal: { ...proposal, action: 'create_payment' } } })
  await expect(page.getByRole('button', { name: '确认发起支付', exact: true })).toBeEnabled()
  await expect(page.getByRole('button', { name: '回查结果', exact: true })).toBeVisible()
})
