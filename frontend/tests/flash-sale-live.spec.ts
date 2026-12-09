import { test, expect } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'

// Explicit opt-in: real local simulator writes to dedicated acceptance accounts.
test.skip(process.env.FLASH_SALE_LIVE !== '1', 'requires prepared local acceptance fixtures')
const evidence = 'D:/agent-datasets/flash-sale-microservices-20261113'
for (const [index, action] of ['cancel', 'simulate-pay'].entries()) {
  test(`live 15175 flash sale ${action}`, async ({ page, context, baseURL }) => {
    const accounts = JSON.parse(readFileSync(`${evidence}/accounts.private.json`, 'utf8'))
    const campaign = JSON.parse(readFileSync(`${evidence}/demo-campaign.json`, 'utf8'))
    await expect.poll(() => execFileSync('docker', ['exec', 'shop-redis', 'redis-cli', '--raw', 'GET', `flash:{flash-sale}:campaign:${campaign.campaignId}:ready`], { encoding: 'utf8', timeout: 10000 }).trim(), { timeout: 60000 }).toBe('1')
    const { username, password } = accounts[index]
    const login = await context.request.post('/api/commerce-demo/login', { data: { username, password }, headers: { Origin: baseURL! } })
    expect(login.status()).toBe(200)
    const { csrfToken } = await login.json()
    const bootstrap = await context.request.get('/api/commerce-demo/workspace', { headers: { Origin: baseURL!, 'X-CSRF-Token': csrfToken } })
    expect(bootstrap.status()).toBe(200)
    const accepted = await context.request.post(`/api/commerce-demo/workspace/benefits/${campaign.campaignId}/purchase`, {
      headers: { Origin: baseURL!, 'X-CSRF-Token': csrfToken }, data: { confirmation: '确认参加抢购' },
    })
    expect(accepted.status()).toBe(200)
    const { orderId } = await accepted.json()
    await expect.poll(async () => {
      const response = await context.request.get('/api/commerce-demo/workspace/benefits', { headers: { Origin: baseURL!, 'X-CSRF-Token': csrfToken } })
      return (await response.json()).purchases?.find((p: { id: string }) => p.id === orderId)?.status
    }, { timeout: 60000 }).toBe('PENDING_PAYMENT')
    await page.goto('/#benefits')
    const card = page.locator('.benefit-grid article').filter({ hasText: orderId })
    await expect(card).toBeVisible()
    await card.getByRole('button', { name: action === 'cancel' ? '取消抢购订单' : '本地模拟支付', exact: true }).click()
    const confirmation = action === 'cancel' ? '确认取消抢购订单' : '确认本地模拟支付'
    await page.getByRole('region', { name: '确认抢购订单操作' }).getByRole('button', { name: confirmation, exact: true }).click()
    await expect(card).toContainText(action === 'cancel' ? '已取消' : '已模拟支付', { timeout: 30000 })
    await card.screenshot({ path: `${evidence}/live-${action}.png` })
  })
}
