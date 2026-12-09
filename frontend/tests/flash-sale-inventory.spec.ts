import { expect, test } from '@playwright/test'

for (const action of ['simulate-pay', 'cancel'] as const) {
  test(`flash sale ${action} requires explicit confirmation and shows recoverable state`, async ({ page }) => {
    const id = 'abc00000-1111-2222-3333-444444444444'
    let status = 'PENDING_PAYMENT'
    const writes: unknown[] = []
    await page.route('**/api/**', async route => {
      const request = route.request(), path = new URL(request.url()).pathname.replace(/^\/api\/(commerce-demo|browser)/, '')
      if (path === '/capability') return route.fulfill({ json: { enabled: true, paymentSimulationEnabled: true } })
      if (path === '/me') return route.fulfill({ json: { authenticated: true, username: 'flash-test', csrfToken: 'fixture-csrf' } })
      if (path === '/transactions/current') return route.fulfill({ json: { checkout: null } })
      if (path === '/search-agent-v2/replays') return route.fulfill({ json: { cases: [] } })
      if (path === '/search-agent-v2/state') return route.fulfill({ json: { taskId: 'fixture', jobId: null, status: 'idle', events: [], result: null } })
      if (path === '/workspace') return route.fulfill({ json: { conversationId: 'b'.repeat(32), messages: [], cards: [], checkout: null, selection: null } })
      if (path === '/workspace/benefits') return route.fulfill({ json: { coupons: [], campaigns: [], purchases: [
        { id, campaignId: '1', amountMinor: 19900, status, inventoryManaged: true },
        { id: 'legacy', campaignId: '2', amountMinor: 100, status: 'PENDING_PAYMENT', inventoryManaged: false },
      ] } })
      if (path === `/workspace/benefits/orders/${id}/${action}`) {
        writes.push(request.postDataJSON()); status = action === 'cancel' ? 'CANCELLING' : 'PAYING'
        return route.fulfill({ json: { id, status } })
      }
      if (path === '/workspace/favorites') return route.fulfill({ json: { products: [] } })
      if (path === '/search-agent-v2/conversations') return route.fulfill({ json: { conversations: [] } })
      return route.fulfill({ json: {} })
    })
    await page.goto('/#benefits')
    await expect(page.getByText('历史抢购记录，仅供查看。')).toBeVisible()
    const name = action === 'cancel' ? '取消抢购订单' : '本地模拟支付'
    await expect(page.getByRole('button', { name, exact: true })).toHaveCount(1)
    await page.getByRole('button', { name, exact: true }).click()
    expect(writes).toEqual([])
    const confirm = action === 'cancel' ? '确认取消抢购订单' : '确认本地模拟支付'
    await page.getByRole('region', { name: '确认抢购订单操作' }).getByRole('button', { name: confirm, exact: true }).click()
    await expect(page.getByRole('status')).toContainText(action === 'cancel' ? '取消处理中' : '支付确认中')
    expect(writes).toEqual([{ confirmation: confirm }])
    status = action === 'cancel' ? 'CANCELLED' : 'PAID'
    await page.getByRole('button', { name: '刷新我的权益与抢购' }).click()
    await expect(page.getByText(action === 'cancel' ? '已取消' : '已模拟支付', { exact: true })).toBeVisible()
    expect(writes).toHaveLength(1)
  })
}
