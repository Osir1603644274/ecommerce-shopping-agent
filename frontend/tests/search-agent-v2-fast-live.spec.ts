import { test, expect, request } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { randomBytes, randomUUID } from 'node:crypto'

test('chat layout, real ANN search, history, comparison, confirmed commerce and worker cancellation', async ({
  page,
  context,
}) => {
  test.skip(
    process.env.RUN_V2_FAST_ACCEPTANCE !== '1',
    'Explicit local real-model and simulated commerce acceptance',
  )
  test.setTimeout(1200000)
  const base = 'http://127.0.0.1:15175',
    out = 'D:/agent-datasets/search-agent-v2-fast-20261110'
  const design = 'F:/agent/designs/search-agent-chat-20261110'
  expect(process.env.PW_BASE_URL).toBe(base)
  mkdirSync(design, { recursive: true })
  const account = {
    username: 'v2fast_20261110_' + randomBytes(3).toString('hex'),
    password: randomBytes(20).toString('base64url'),
  }
  const registration = await request.newContext({
    baseURL: base,
    extraHTTPHeaders: { Origin: base },
  })
  const registered = await registration.post('/api/commerce-demo/register', { data: account })
  expect(registered.ok()).toBe(true)
  await registration.dispose()
  writeFileSync(`${out}/browser-account.private.json`, JSON.stringify({ account }))
  const errors: string[] = [],
    traffic: { path: string; status: number }[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (r.url().includes('/api/commerce-demo/'))
      traffic.push({ path: new URL(r.url()).pathname, status: r.status() })
  })
  await page.goto('/#guide')
  await expect(page.getByRole('heading', { name: '今天想找点什么？' })).toBeVisible()
  await expect(page.getByLabel('购物需求', { exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '切换侧栏', exact: true }).click()
  await expect(page.locator('.sidebar')).toBeHidden()
  await page.getByRole('button', { name: '切换侧栏', exact: true }).click()
  await expect(page.locator('.sidebar')).toBeVisible()
  await page.screenshot({ path: `${design}/desktop-empty.png`, fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.getByRole('button', { name: '切换侧栏', exact: true }).click()
  await expect(page.locator('.sidebar')).toBeInViewport()
  await page.getByRole('button', { name: '关闭侧栏', exact: true }).click()
  await page.screenshot({ path: `${design}/mobile-empty.png`, fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  const input = page.getByLabel('购物需求', { exact: true })
  await input.fill('测试')
  await input.press('Shift+Enter')
  await expect(input).toHaveValue('测试\n')
  await input.fill('华为手机10000元以内')
  const started = Date.now()
  await input.press('Enter')
  await expect(page.locator('.sa-v2-working')).toBeVisible()
  await expect(page.locator('.sa-v2-products article').first()).toBeVisible({ timeout: 900000 })
  await expect(page.locator('.sa-v2-working')).toHaveCount(0)
  const boot = await (
    await context.request.get('/api/commerce-demo/workspace', { headers: { Origin: base } })
  ).json()
  const headers = { Origin: base, 'X-CSRF-Token': boot.csrfToken }
  const state = async () => {
    const r = await context.request.get('/api/commerce-demo/search-agent-v2/state', { headers })
    expect(r.ok()).toBe(true)
    return r.json()
  }
  const search = await state()
  expect(search.status).toBe('completed')
  expect(search.result.runtime_profile).toBe('persistent')
  const searchSeconds = (Date.now() - started) / 1000
  const pids = [
    ...new Set(
      search.events
        .filter((e: { workerPid?: number }) => e.workerPid)
        .map((e: { workerPid: number }) => e.workerPid),
    ),
  ]
  expect(pids).toHaveLength(1)
  const lastLoads = search.events
    .filter((e: { modelLoads?: object }) => e.modelLoads)
    .at(-1).modelLoads
  expect(Object.values(lastLoads)).toEqual(Object.values(lastLoads).map(() => 1))
  expect(search.result.state.constraints.budget.max_cents).toBe(1000000)
  await page.screenshot({ path: `${design}/desktop-search.png`, fullPage: true })
  await page.getByRole('button', { name: '新对话', exact: true }).click()
  await expect(page.getByRole('heading', { name: '今天想找点什么？' })).toBeVisible()
  await page
    .locator('.v2-history')
    .getByRole('button', { name: '华为手机10000元以内', exact: true })
    .click()
  await expect(page.locator('.sa-v2-products article').first()).toBeVisible()
  await expect(page.locator('.sa-v2-notice')).toContainText('重新核对')
  await input.fill('比较第一个和第二个，标题中标注了哪些存储或型号信息？')
  await input.press('Enter')
  await expect(page.locator('.sa-v2-working')).toBeVisible()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0, { timeout: 300000 })
  const compared = await state()
  expect(compared.status).toBe('completed')
  expect(compared.result.state.references).toEqual(search.result.state.shown.slice(0, 2))
  const selected = compared.result.products.find(
    (p: { commerce?: { purchasable: boolean } }) => p.commerce?.purchasable,
  )
  expect(selected).toBeTruthy()
  const card = page
    .locator('.sa-v2-products article')
    .filter({ has: page.getByText(selected.id, { exact: true }) })
  await expect(card).toBeVisible()
  await card.getByRole('button', { name: '选择并购买', exact: true }).click()
  await page.getByRole('button', { name: '预览订单', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '登录账户', exact: true })).toBeVisible()
  await page.getByLabel('用户名', { exact: true }).fill(account.username)
  await page.getByLabel('密码', { exact: true }).fill(account.password)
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
  const me = await (
    await context.request.get('/api/commerce-demo/me', { headers: { Origin: base } })
  ).json()
  const authHeaders = { Origin: base, 'X-CSRF-Token': me.csrfToken }
  const before = await (
    await context.request.get('/api/commerce-demo/search-agent-v2/state', { headers: authHeaders })
  ).json()
  const turn = await context.request.post('/api/commerce-demo/search-agent-v2/turn', {
    headers: authHeaders,
    data: { message: '请详细比较这两款商品，但只引用标题证据', request_id: randomUUID() },
  })
  expect(turn.ok()).toBe(true)
  await expect
    .poll(
      async () =>
        (
          (
            await (
              await context.request.get('/api/commerce-demo/search-agent-v2/state', {
                headers: authHeaders,
              })
            ).json()
          ).events ?? []
        ).length,
      { timeout: 15000 },
    )
    .toBeGreaterThan(0)
  const cancel = await context.request.post('/api/commerce-demo/search-agent-v2/cancel', {
    headers: authHeaders,
  })
  expect(cancel.ok()).toBe(true)
  const cancelled = await cancel.json()
  expect(cancelled.status).toBe('cancelled')
  expect(cancelled.result.state.history).toEqual(before.result.state.history)
  const again = await context.request.post('/api/commerce-demo/search-agent-v2/turn', {
    headers: authHeaders,
    data: { message: '你好', request_id: randomUUID() },
  })
  expect(again.ok()).toBe(true)
  let recovered = before
  await expect
    .poll(
      async () => {
        recovered = await (
          await context.request.get('/api/commerce-demo/search-agent-v2/state', {
            headers: authHeaders,
          })
        ).json()
        return recovered.status
      },
      { timeout: 120000 },
    )
    .toBe('completed')
  const reused = recovered.events.filter((e: { workerPid?: number }) => e.workerPid).at(-1)
  expect(reused.workerPid).toBe(pids[0])
  expect(Object.values(reused.modelLoads)).toEqual(Object.values(reused.modelLoads).map(() => 1))
  writeFileSync(
    `${out}/browser-session.private.json`,
    JSON.stringify({
      account,
      cookies: await context.cookies(),
      csrf: me.csrfToken,
      selected,
      order,
      payment,
      snapshot: before,
    }),
  )
  writeFileSync(
    `${out}/browser-journey.json`,
    JSON.stringify(
      {
        status: 'PASS',
        realModels: true,
        searchSeconds,
        workerPids: pids,
        modelLoads: lastLoads,
        historyRestored: true,
        comparisonReferences: compared.result.state.references,
        sourceId: selected.id,
        productId: selected.commerce.product_id,
        orderId: order.id,
        paymentId: payment.id,
        paid: true,
        cancelDidNotCommit: true,
        workerReusedAfterCancellation: true,
        traffic,
        errors,
      },
      null,
      2,
    ),
  )
  expect(errors).toEqual([])
})
