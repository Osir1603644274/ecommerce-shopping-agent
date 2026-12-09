import { test, expect, type Page } from '@playwright/test'
import { randomBytes } from 'node:crypto'

// Opt-in only: creates independent accounts and cancels its own test order.
test.skip(process.env.BROWSER_SESSION_LIVE !== '1', 'requires the local Java browser boundary')

test('multiple tabs keep login, share CSRF, and reuse one confirmed order', async ({ page, context, baseURL }) => {
  test.setTimeout(90000)
  const credentials = { username: `csrf_tabs_${randomBytes(5).toString('hex')}`, password: randomBytes(24).toString('base64url') }
  const registered = await context.request.post('/api/browser/register', { headers: { Origin: baseURL! }, data: credentials })
  expect(registered.ok()).toBeTruthy()
  const { csrfToken } = await registered.json()
  const headers = { Origin: baseURL!, 'X-CSRF-Token': csrfToken }
  const second = await context.newPage()
  const errors: string[] = []
  for (const tab of [page, second]) tab.on('pageerror', error => errors.push(error.message))
  async function open(tab: Page) {
    const response = tab.waitForResponse(r => r.url().endsWith('/api/browser/me') && r.ok())
    // Change the document URL: a hash-only navigation does not bootstrap /me.
    await tab.goto(`/?session-check=${randomBytes(4).toString('hex')}#guide`)
    expect((await (await response).json()).csrfToken).toBe(csrfToken)
    await expect(tab.getByLabel('购物需求', { exact: true })).toBeVisible()
  }
  let orderId: string | undefined
  try {
    await open(page)
    await open(second)
    const orders = page.waitForResponse(r => r.url().includes('/api/browser/orders/page'))
    await page.getByRole('button', { name: '我的订单', exact: true }).click()
    expect((await orders).status()).toBe(200)
    await expect(page.getByRole('button', { name: '登录 / 注册', exact: true })).toHaveCount(0)
    const preview = await context.request.post('/api/browser/transactions/preview', { headers, data: { productId: '72233', quantity: 1 } })
    expect(preview.ok()).toBeTruthy()
    const confirmationId = (await preview.json()).proposal.confirmationId
    await open(page)
    await open(second)
    for (const tab of [page, second]) {
      await tab.getByRole('button', { name: '打开商品与交易', exact: true }).click()
      await expect(tab.getByRole('button', { name: '确认下单', exact: true })).toBeVisible()
    }
    for (const tab of [page, second]) {
      const response = tab.waitForResponse(r => r.url().endsWith('/api/browser/transactions/confirm'))
      await tab.getByRole('button', { name: '确认下单', exact: true }).click()
      const reply = await response
      expect(reply.status()).toBe(200)
      const result = (await reply.json()).outcome.result
      if (orderId) expect(result.id).toBe(orderId)
      orderId = result.id
    }
    const receipt = await context.request.post('/api/browser/transactions/reconcile', { headers, data: { confirmationId } })
    expect((await receipt.json()).outcome.result.id).toBe(orderId)
    expect(errors).toEqual([])
    await page.screenshot({ path: test.info().outputPath('first-tab-confirmed.png') })
    await second.screenshot({ path: test.info().outputPath('second-tab-confirmed.png') })
  } finally {
    if (orderId) {
      const preview = await context.request.post('/api/browser/transactions/cancel-preview', { headers, data: { orderId } })
      expect(preview.ok()).toBeTruthy()
      const result = await context.request.post('/api/browser/transactions/confirm', { headers, data: { confirmationId: (await preview.json()).proposal.confirmationId } })
      expect((await result.json()).outcome.result.status).toBe('CANCELLED')
    }
  }
  const cookie = (await context.cookies()).find(c => c.name === 'commerce_demo_session')!
  const logout = await context.request.post('/api/browser/logout', { headers })
  expect(logout.ok()).toBeTruthy()
  const stale = await context.request.get('/api/browser/transactions/current', { headers: { ...headers, Cookie: `${cookie.name}=${cookie.value}` } })
  expect(stale.status()).toBe(401)
})
