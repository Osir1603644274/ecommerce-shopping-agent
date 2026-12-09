import { expect, test } from '@playwright/test'
import { randomBytes } from 'node:crypto'

test.skip(process.env.BROWSER_SESSION_LIVE !== '1', 'requires the local browser gateway and trade services')

test('a tab recovers its preview and the original order after both confirmation replies are lost', async ({ page, context, baseURL }) => {
  test.setTimeout(90000)
  const signup = await context.request.post('/api/browser/register', { headers: { Origin: baseURL! },
    data: { username: 'tab_' + randomBytes(6).toString('hex'), password: randomBytes(24).toString('hex') } })
  expect(signup.ok()).toBeTruthy()
  const headers = { Origin: baseURL!, 'X-CSRF-Token': (await signup.json()).csrfToken }
  const productId = '72233'
  // Start at the selected-product screen. Every checkout request goes to the live gateway.
  await context.route('**/api/commerce-demo/workspace', async route => {
    const response = await route.fetch({ headers: { ...route.request().headers(), Origin: baseURL! } })
    const workspace = await response.json()
    await route.fulfill({ response, json: { ...workspace, selection: { quantity: 1, product: {
      id: productId, title: '测试商品', brand: '', currency: 'CNY', priceMinor: null, purchasable: true,
    } } } })
  })
  let key = ''
  const orders: string[] = []
  try {
    await page.goto('/#guide')
    await page.getByRole('button', { name: '打开商品与交易' }).click()
    const response = page.waitForResponse(r => r.url().endsWith('/api/browser/orders/preview'))
    await page.getByRole('button', { name: '预览订单' }).click()
    const { confirmationId, preview } = await (await response).json()
    key = confirmationId
    await expect(page.getByRole('button', { name: '确认下单' })).toBeVisible()
    await page.reload()
    await expect(page.getByRole('button', { name: '确认下单' })).toBeVisible()
    const other = await context.newPage()
    await other.goto('/#guide')
    await other.getByRole('button', { name: '打开商品与交易' }).click()
    await expect(other.getByRole('button', { name: '预览订单' })).toBeVisible()
    await other.close()

    const input = { itemType: 'PRODUCT', itemId: productId, quantity: 1,
      expectedUnitPriceMinor: preview.unitPriceMinor, expectedPayableMinor: preview.payableMinor }
    const stale = await context.request.post('/api/browser/orders/confirm', { headers: { ...headers, 'Idempotency-Key': key },
      data: { ...input, expectedPayableMinor: preview.payableMinor + 1 } })
    expect(stale.status()).toBe(409)
    const lookup = '/api/browser/orders/by-idempotency-key/' + key
    expect((await context.request.get(lookup, { headers })).status()).toBe(404)

    await page.route('**' + lookup, route => route.abort())
    await page.route('**/api/browser/orders/confirm', async route => {
      expect(route.request().headers()['idempotency-key']).toBe(key)
      const accepted = await route.fetch({ headers: { ...route.request().headers(), Origin: baseURL! } })
      expect(accepted.ok(), await accepted.text()).toBeTruthy()
      orders.push((await accepted.json()).id)
      await route.abort()
    })
    await page.getByRole('button', { name: '确认下单' }).click()
    await expect.poll(() => orders.length).toBe(2)
    expect(new Set(orders).size).toBe(1)
    await page.unroute('**' + lookup)
    const recovered = page.waitForResponse(r => r.url().endsWith(lookup) && r.ok())
    await page.reload()
    const order = await (await recovered).json()
    expect(order.id).toBe(orders[0])
    await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
    await expect(page.getByText('订单号：' + order.orderNo)).toBeVisible()
    const history = await context.request.get('/api/browser/orders/page?size=20', { headers })
    expect((await history.json()).orders.map((o: { id: string }) => o.id)).toEqual([order.id])
  } finally {
    if (key) {
      const stored = await context.request.get('/api/browser/orders/by-idempotency-key/' + key, { headers })
      if (stored.ok()) {
        const cancel = await context.request.post('/api/browser/transactions/cancel-preview', { headers, data: { orderId: (await stored.json()).id } })
        const confirmed = await context.request.post('/api/browser/transactions/confirm', { headers,
          data: { confirmationId: (await cancel.json()).proposal.confirmationId } })
        expect((await confirmed.json()).outcome.result.status).toBe('CANCELLED')
      }
    }
  }
})
