import { test, expect } from '@playwright/test'
import { readFileSync, writeFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'

test.skip(process.env.CONFIRMATION_KEY_LIVE !== '1', 'explicit owned fixture and isolated fault service required')
test.describe.configure({ mode: 'serial' })
const out = 'D:/agent-confirmation-key-20261119'
const isolated = 'http://127.0.0.1:18321'
const results: unknown[] = []
for (const mode of ['normal', 'first-timeout', 'both-timeout', 'long']) test(`live ${mode}: only same-command recovery and one actual order`, async ({ page, context, baseURL }) => {
  test.setTimeout(90000)
  const fixture = JSON.parse(readFileSync(`${out}/fixture.json`, 'utf8'))
  execFileSync('docker', ['exec', fixture.proxy, 'sh', '-c', 'printf %s "$1" > /tmp/mode', 'fixture', mode])
  const credentials = { username: `recovery1119_${randomBytes(5).toString('hex')}`, password: randomBytes(20).toString('hex') }
  const registration = await context.request.post('/api/browser/register', { headers: { Origin: baseURL! }, data: credentials })
  expect(registration.ok()).toBeTruthy()
  const { csrfToken } = await registration.json()
  const headers = { Origin: isolated, 'X-CSRF-Token': csrfToken }
  const business = async (path: string, data: unknown) => {
    const r = await context.request.post(isolated + '/api/browser/transactions/' + path, { headers, data, timeout: 15000 })
    expect(r.ok(), await r.text()).toBeTruthy(); return r.json()
  }
  const preview = await business('preview', { productId: fixture.itemId, quantity: 1 })
  let orderId: string | undefined
  const writes: string[] = [], queryTimes: number[] = [], errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/api/browser/transactions/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname
    if (path.endsWith('/confirm')) writes.push(path)
    if (path.endsWith('/reconcile')) queryTimes.push(Date.now())
    const response = await route.fetch({ url: isolated + path, headers: { ...req.headers(), host: new URL(isolated).host, origin: isolated }, timeout: 20000 })
    await route.fulfill({ response })
  })
  try {
    await page.goto('/#guide')
    await page.getByRole('button', { name: '打开商品与交易', exact: true }).click()
    await expect(page.getByRole('button', { name: '确认下单', exact: true })).toBeEnabled()
    await expect(page.getByRole('button', { name: /刷新订单状态|回查结果/ })).toHaveCount(0)
    if (mode === 'normal') await page.screenshot({ path: `${out}/live-initial.png` })
    const started = Date.now()
    await page.getByRole('button', { name: '确认下单', exact: true }).click()
    if (mode === 'long') {
      await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toBeVisible({ timeout: 12000 })
      const appeared = Date.now() - started
      expect(appeared).toBeGreaterThanOrEqual(7800)
      await page.screenshot({ path: `${out}/live-long-wait.png` })
      await expect.poll(() => queryTimes.length, { timeout: 30000 }).toBe(4)
      await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toBeEnabled()
      await page.getByRole('button', { name: '刷新订单状态', exact: true }).click()
    }
    await expect(page.getByText('订单已创建', { exact: true })).toBeVisible({ timeout: 20000 })
    const elapsedSeconds = (Date.now() - started) / 1000
    const receipt = await business('reconcile', { confirmationId: preview.proposal.confirmationId })
    orderId = receipt.outcome.result.id
    expect(writes).toHaveLength(1)
    expect(queryTimes).toHaveLength(mode === 'long' ? 5 : mode === 'both-timeout' ? 1 : 0)
    const events = execFileSync('docker', ['exec', fixture.proxy, 'cat', '/tmp/events.jsonl'], { encoding: 'utf8' }).trim().split('\n').map(s => JSON.parse(s)).filter(e => e.key === preview.proposal.confirmationId)
    const posts = events.filter(e => e.method === 'POST')
    expect(posts).toHaveLength(mode === 'normal' ? 1 : 2)
    expect(new Set(posts.map(e => e.key)).size).toBe(1)
    expect(posts[0].key).toBe(preview.proposal.confirmationId)
    expect(new Set(posts.map(e => e.bodySha256)).size).toBe(1)
    expect(events.slice(0, posts.length).map(e => e.method)).toEqual(posts.map(() => 'POST'))
    const orders = await context.request.get('/api/browser/orders/page?size=20', { headers: { Origin: baseURL!, 'X-CSRF-Token': csrfToken } })
    expect(orders.ok()).toBeTruthy()
    const list = await orders.json()
    writeFileSync(`${out}/orders-${mode}.json`, JSON.stringify(list, null, 2))
    await page.setViewportSize({ width: 390, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: `${out}/live-${mode}-success-mobile.png` })
    expect(errors).toEqual([])
    results.push({ mode, status: 'PASS', confirmationId: preview.proposal.confirmationId, username: credentials.username, orderId, elapsedSeconds, browserConfirms: writes.length, automaticOrManualQueries: queryTimes.length, events, errors })
  } finally {
    // Clean up this exact account's command only, including failures after a lost receipt.
    if (!orderId) {
      const result = await business('reconcile', { confirmationId: preview.proposal.confirmationId })
      orderId = result.outcome?.result?.id
    }
    if (orderId) {
      const cancel = await business('cancel-preview', { orderId })
      const result = await business('confirm', { confirmationId: cancel.proposal.confirmationId })
      expect(result.outcome.result.status).toBe('CANCELLED')
    }
    writeFileSync(`${out}/ui-isolated-results.json`, JSON.stringify(results, null, 2))
  }
})
