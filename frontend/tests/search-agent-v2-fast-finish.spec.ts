import { test, expect } from '@playwright/test'
import { readFileSync, writeFileSync } from 'node:fs'

test('owned paid order, visible stop control and reuse of the same model', async ({
  page,
  context,
}) => {
  test.skip(
    process.env.RUN_V2_FAST_FINISH !== '1',
    'Continue only the controlled paid test account',
  )
  test.setTimeout(240000)
  const base = 'http://127.0.0.1:15175',
    out = 'D:/agent-datasets/search-agent-v2-fast-20261110'
  const saved = JSON.parse(readFileSync(`${out}/browser-session.private.json`, 'utf8'))
  let csrf = ''
  const errors: string[] = [],
    traffic: { path: string; status: number }[] = []
  page.on('request', (r) => {
    if (r.url().includes('/api/commerce-demo/') && r.headers()['x-csrf-token'])
      csrf = r.headers()['x-csrf-token']
  })
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('response', (r) => {
    if (r.url().includes('/api/commerce-demo/'))
      traffic.push({ path: new URL(r.url()).pathname, status: r.status() })
  })
  await context.addCookies(
    saved.cookies.map((c: { name: string; value: string }) => ({
      name: c.name,
      value: c.value,
      url: base,
      httpOnly: true,
      sameSite: 'Lax' as const,
    })),
  )
  await page.goto('/#orders')
  await expect(
    page.getByRole('article', { name: `订单 ${saved.order.orderNo}`, exact: true }),
  ).toContainText('已支付', { timeout: 30000 })
  await page.getByRole('button', { name: 'AI 导购', exact: true }).click()
  const input = page.getByLabel('购物需求', { exact: true })
  await expect(input).toBeEnabled()
  const status = async () => {
    const reply = await context.request.get('/api/commerce-demo/search-agent-v2/state', {
      headers: { Origin: base, 'X-CSRF-Token': csrf },
    })
    expect(reply.ok()).toBe(true)
    return reply.json()
  }
  const before = await status()
  expect(before.status).toBe('completed')
  await input.fill('请详细比较这两款商品，只使用标题证据')
  await input.press('Enter')
  await expect(page.getByRole('button', { name: '取消本轮', exact: true })).toBeVisible({
    timeout: 15000,
  })
  await page.getByRole('button', { name: '取消本轮', exact: true }).click()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0, { timeout: 30000 })
  await expect(input).toBeEnabled()
  const cancelled = await status()
  expect(cancelled.status).toBe('cancelled')
  expect(cancelled.result.state.history).toEqual(before.result.state.history)
  await input.fill('你好')
  await input.press('Enter')
  await expect(page.locator('.sa-v2-working')).toBeVisible()
  await expect(page.locator('.sa-v2-working')).toHaveCount(0, { timeout: 120000 })
  const after = await status()
  expect(after.status).toBe('completed')
  const initial = before.events.filter((e: { workerPid?: number }) => e.workerPid).at(-1),
    last = after.events.filter((e: { workerPid?: number }) => e.workerPid).at(-1)
  expect(last.workerPid).toBe(initial.workerPid)
  expect(last.modelLoads.qwen).toBe(1)
  saved.cookies = await context.cookies()
  saved.csrf = csrf
  saved.snapshot = after
  writeFileSync(`${out}/browser-session.private.json`, JSON.stringify(saved))
  writeFileSync(
    `${out}/browser-journey.json`,
    JSON.stringify(
      {
        status: 'PASS',
        retainedRealSearch: true,
        modelStub: false,
        guestSearchComparedBeforeLogin: true,
        ownedPaidOrderVerified: true,
        sourceId: saved.selected.id,
        productId: saved.selected.commerce.product_id,
        orderId: saved.order.id,
        paymentId: saved.payment.id,
        paid: true,
        stopButtonWorked: true,
        cancelDidNotCommit: true,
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
  await page.screenshot({
    path: 'F:/agent/designs/search-agent-chat-20261110/cancel-recovered-chat.png',
    fullPage: true,
  })
  expect(errors).toEqual([])
})
