import { test, expect } from '@playwright/test'
import { readFileSync, writeFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
test.skip(process.env.CONFIRMATION_KEY_PRODUCTION !== '1', 'explicit independent account on deployed 15175 required')
test('deployed gateway UI sends only confirmationId and stores it as the actual order key', async ({ page, context, baseURL }) => {
  test.setTimeout(45000)
  const out = 'D:/agent-confirmation-key-20261119'
  const fixture = JSON.parse(readFileSync(`${out}/fixture.json`, 'utf8'))
  const credentials = { username: `cfm_ui_${randomBytes(5).toString('hex')}`, password: randomBytes(20).toString('hex') }
  const reg = await context.request.post('/api/browser/register', { headers: { Origin: baseURL! }, data: credentials })
  expect(reg.ok()).toBeTruthy()
  const { csrfToken } = await reg.json()
  const headers = { Origin: baseURL!, 'X-CSRF-Token': csrfToken }
  const call = async (path: string, data: unknown) => {
    const r = await context.request.post('/api/browser/transactions/' + path, { headers, data })
    expect(r.ok(), await r.text()).toBeTruthy(); return r.json()
  }
  const preview = await call('preview', { productId: fixture.itemId, quantity: 1 })
  const id = preview.proposal.confirmationId
  const submissions: unknown[] = [], errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  page.on('request', r => { if (r.url().endsWith('/api/browser/transactions/confirm')) submissions.push(r.postDataJSON()) })
  let orderId: string | undefined
  try {
    await page.goto('/#guide')
    await page.getByRole('button', { name: '打开商品与交易', exact: true }).click()
    await expect(page.getByRole('button', { name: '刷新订单状态', exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: '确认下单', exact: true }).click()
    await expect(page.getByText('订单已创建', { exact: true })).toBeVisible()
    expect(submissions).toEqual([{ confirmationId: id }])
    const receipt = await call('reconcile', { confirmationId: id })
    orderId = receipt.outcome.result.id
    const cmd = JSON.parse(execFileSync('docker', ['exec', 'shop-redis', 'redis-cli', '-n', '0', '--raw', 'GET', 'commerce:java:command:' + id], { encoding: 'utf8' }))
    expect(cmd.id).toBe(id); expect(cmd).not.toHaveProperty('idempotencyKey')
    expect(cmd.state).toBe('succeeded'); expect(cmd.outcome.result.id).toBe(orderId)
    await page.screenshot({ path: `${out}/15175-deployed-confirmed.png` })
    expect(errors).toEqual([])
    writeFileSync(`${out}/15175-production-ui.json`, JSON.stringify({ status: 'PASS', username: credentials.username, confirmationId: id, orderId, storedKeyFieldAbsent: true, submissions, errors }, null, 2))
  } finally {
    if (!orderId) orderId = (await call('reconcile', { confirmationId: id })).outcome?.result?.id
    if (orderId) {
      const p = await call('cancel-preview', { orderId })
      const cancelled = await call('confirm', { confirmationId: p.proposal.confirmationId })
      expect(cancelled.outcome.result.status).toBe('CANCELLED')
    }
  }
})
