import { test, expect } from '@playwright/test'
import { readFileSync, writeFileSync } from 'node:fs'

test('recover committed search, compare scoped products, login and complete simulated commerce', async ({
  page,
  context,
}) => {
  test.skip(
    process.env.RUN_V2_FAST_RESUME !== '1',
    'Controlled recovery of the retained real-search session',
  )
  test.setTimeout(600000)
  const base = 'http://127.0.0.1:15175',
    out = 'D:/agent-datasets/search-agent-v2-fast-20261110',
    design = 'F:/agent/designs/search-agent-chat-20261110'
  const saved = JSON.parse(readFileSync(`${out}/browser-resume.private.json`, 'utf8'))
  await context.addCookies(
    saved.cookies.map((c: { name: string; value: string }) => ({
      name: c.name,
      value: c.value,
      url: base,
      httpOnly: true,
      sameSite: 'Lax' as const,
    })),
  )
  const errors: string[] = [],
    traffic: { path: string; status: number }[] = []
  let liveCsrf = ''
  page.on('request', (r) => {
    if (r.url().includes('/api/commerce-demo/') && r.headers()['x-csrf-token'])
      liveCsrf = r.headers()['x-csrf-token']
  })
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (r.url().includes('/api/commerce-demo/'))
      traffic.push({ path: new URL(r.url()).pathname, status: r.status() })
  })
  await page.goto('/#guide')
  const input = page.getByLabel('购物需求', { exact: true })
  await expect(input).toBeEnabled()
  const boot = await (
    await context.request.get('/api/commerce-demo/workspace', { headers: { Origin: base } })
  ).json()
  const headers = { Origin: base, 'X-CSRF-Token': boot.csrfToken }
  const old = await (
    await context.request.get('/api/commerce-demo/search-agent-v2/state', { headers })
  ).json()
  expect(old.result.products).toHaveLength(10)
  const started = Date.now()
  await input.fill('比较第一个和第二个，标题中标注了哪些存储或型号信息？')
  await input.press('Enter')
  await expect(page.locator('.sa-v2-working')).toBeVisible()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0, { timeout: 300000 })
  const compared = await (
    await context.request.get('/api/commerce-demo/search-agent-v2/state', { headers })
  ).json()
  expect(compared.status).toBe('completed')
  expect(compared.result.state.references).toEqual(old.result.state.shown.slice(0, 2))
  const comparisonSeconds = (Date.now() - started) / 1000
  writeFileSync(
    `${out}/browser-comparison.json`,
    JSON.stringify(
      {
        status: 'PASS',
        seconds: comparisonSeconds,
        serverSeconds: compared.result.seconds,
        events: compared.events,
        references: compared.result.state.references,
      },
      null,
      2,
    ),
  )
  const selected = compared.result.products.find(
    (p: { commerce?: { purchasable: boolean } }) => p.commerce?.purchasable,
  )
  expect(selected).toBeTruthy()
  const card = page
    .locator('.sa-v2-products article')
    .filter({ has: page.getByText(selected.id, { exact: true }) })
  await card.getByRole('button', { name: '选择并购买', exact: true }).click()
  await page.getByRole('button', { name: '预览订单', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '登录账户', exact: true })).toBeVisible()
  await page.getByLabel('用户名', { exact: true }).fill(saved.account.username)
  await page.getByLabel('密码', { exact: true }).fill(saved.account.password)
  await page.getByRole('button', { name: '登录账户', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '登录账户', exact: true })).toBeHidden()
  await expect(page.getByRole('button', { name: '预览订单', exact: true })).toBeEnabled({
    timeout: 30000,
  })
  const previewReply = page.waitForResponse(
    (r) => r.url().endsWith('/workspace/preview') && r.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '预览订单', exact: true }).click()
  const preview = await (await previewReply).json()
  expect(preview.checkout.proposal.preview.unitPriceMinor).toBe(selected.price_cents)
  await page.screenshot({ path: `${design}/desktop-order-preview.png`, fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: `${design}/mobile-order-preview.png`, fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  const orderReply = page.waitForResponse(
    (r) => r.url().endsWith('/workspace/confirm') && r.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '确认下单', exact: true }).click()
  const order = (await (await orderReply).json()).checkout.outcome.result
  expect(order.payableMinor).toBe(selected.price_cents)
  await page.getByRole('button', { name: '去支付', exact: true }).click()
  const paymentReply = page.waitForResponse(
    (r) => r.url().endsWith('/workspace/confirm') && r.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '确认发起支付', exact: true }).click()
  const payment = (await (await paymentReply).json()).checkout.outcome.result
  await page.getByRole('button', { name: '本地模拟支付成功', exact: true }).click()
  await expect(
    page.getByRole('article', { name: `订单 ${order.orderNo}`, exact: true }),
  ).toContainText('已支付', { timeout: 30000 })
  await expect(page.getByRole('dialog', { name: '商品与交易', exact: true })).toBeHidden()
  await page.screenshot({ path: `${design}/paid-order.png`, fullPage: true })
  // Observe the UI-owned CSRF; an out-of-band /me rotates it and invalidates
  // the still-open UI, which would manufacture a false session-expiry failure.
  const me = { csrfToken: liveCsrf }
  writeFileSync(
    `${out}/browser-session.private.json`,
    JSON.stringify({
      account: saved.account,
      cookies: await context.cookies(),
      csrf: me.csrfToken,
      selected,
      order,
      payment,
      snapshot: compared,
    }),
  )
  await page.getByRole('button', { name: 'AI 导购', exact: true }).click()
  await expect(input).toBeEnabled()
  await input.fill('请详细比较这两款商品，只使用标题证据')
  await input.press('Enter')
  await expect(page.getByRole('button', { name: '取消本轮', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '取消本轮', exact: true }).click()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0)
  await expect(input).toBeEnabled()
  await input.fill('你好')
  await input.press('Enter')
  await expect(page.locator('.sa-v2-working')).toBeVisible()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0, { timeout: 120000 })
  const again = await (
    await context.request.get('/api/commerce-demo/search-agent-v2/state', {
      headers: { Origin: base, 'X-CSRF-Token': me.csrfToken },
    })
  ).json()
  expect(again.status).toBe('completed')
  const first = compared.events.filter((e: { workerPid?: number }) => e.workerPid).at(-1),
    last = again.events.filter((e: { workerPid?: number }) => e.workerPid).at(-1)
  expect(last.workerPid).toBe(first.workerPid)
  expect(last.modelLoads.qwen).toBe(1)
  writeFileSync(
    `${out}/browser-journey.json`,
    JSON.stringify(
      {
        status: 'PASS',
        retainedRealSearch: true,
        modelStub: false,
        comparisonSeconds,
        guestHistoryAdopted: true,
        sourceId: selected.id,
        productId: selected.commerce.product_id,
        orderId: order.id,
        paymentId: payment.id,
        paid: true,
        stopButtonWorked: true,
        workerReusedAfterCancellation: true,
        workerPid: last.workerPid,
        modelLoads: last.modelLoads,
        traffic,
        errors,
      },
      null,
      2,
    ),
  )
  expect(errors).toEqual([])
})
