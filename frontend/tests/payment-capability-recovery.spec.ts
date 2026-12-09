import { expect, test } from '@playwright/test'

const checkout = {
  conversationId: 'b'.repeat(32), messages: [], cards: [], selection: null,
  checkout: {
    pending: false,
    proposal: {
      action: 'create_payment', confirmationId: 'cfm-payment-recovery', expiresAt: '2099-01-01T00:00:00Z',
      preview: { title: '支付恢复测试手机', payableMinor: 248300, currency: 'CNY' },
    },
    outcome: { result: { id: 'payment-recovery', orderId: 'order-recovery', status: 'CREATED' } },
  },
}

for (const mode of ['temporary-failure', 'disabled'] as const) {
  test(`payment capability ${mode} remains recoverable without creating another payment`, async ({ page }) => {
    let healthy = false, capabilityReads = 0
    const writes: string[] = []
    await page.route('**/api/commerce-demo/**', async route => {
      const request = route.request()
      const path = new URL(request.url()).pathname.replace('/api/commerce-demo', '')
      if (request.method() !== 'GET') writes.push(path)
      if (path === '/capability') {
        capabilityReads++
        if (!healthy && mode === 'temporary-failure') return route.fulfill({ status: 503, json: { detail: 'starting' } })
        return route.fulfill({ json: { enabled: true, paymentSimulationEnabled: healthy } })
      }
      if (path === '/me') return route.fulfill({ json: { authenticated: true, username: 'recovery-test', csrfToken: 'fixture-csrf' } })
      if (path === '/workspace') return route.fulfill({ json: checkout })
      if (path === '/workspace/favorites') return route.fulfill({ json: { products: [] } })
      if (path === '/search-agent-v2/state') return route.fulfill({ json: { status: 'idle', result: null, events: [], commerceEnabled: true } })
      if (path === '/search-agent-v2/conversations') return route.fulfill({ json: { conversations: [] } })
      if (path === '/search-agent-v2/replays') return route.fulfill({ json: { cases: [] } })
      if (path === '/search-agent-v2/model-readiness') return route.fulfill({ json: { ready: true, status: 'ready' } })
      return route.fulfill({ status: 404, json: { detail: 'fixture endpoint absent' } })
    })
    await page.goto('/#guide')
    await page.getByRole('button', { name: '打开商品与交易', exact: true }).click()
    const drawer = page.getByRole('dialog', { name: '商品与交易', exact: true })
    const pay = drawer.getByRole('button', { name: '本地模拟支付成功', exact: true })
    await expect(pay).toBeDisabled()
    await expect(drawer).toContainText(mode === 'temporary-failure'
      ? '暂未取得模拟支付状态，正在重试。' : '当前服务未开启本地支付模拟。')
    healthy = true
    if (mode === 'disabled') await drawer.getByRole('button', { name: '重新检查支付状态', exact: true }).click()
    // A transient startup failure recovers by itself without a page reload.
    await expect(pay).toBeEnabled({ timeout: 12000 })
    await expect(drawer).toContainText('支付单已创建')
    await expect(drawer).toContainText('order-recovery')
    expect(capabilityReads).toBeGreaterThan(1)
    expect(writes).toEqual([])
  })
}
