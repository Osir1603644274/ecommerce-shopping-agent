import { expect, test } from '@playwright/test'
import type { Checkout, ProductCard, Workspace } from '../src/lib/workspace'

const products: ProductCard[] = [
  { id: 101, title: '手机测试款一', brand: 'TEST', priceMinor: 99000, currency: 'CNY', available: 3, purchasable: true },
  { id: 102, title: '手机测试款二', brand: 'TEST', priceMinor: 109000, currency: 'CNY', available: 3, purchasable: true },
]

const snapshot = {
  status: 'completed', jobId: 'test-job', taskId: 'test-task', replayId: null, commerceEnabled: true, events: [],
  result: {
    decision: { action: 'answer', reason: '测试候选' }, seconds: 0.4,
    trace: [{ query: 'TEST 手机', counts: {} }, { query: 'TEST 手机 续航', counts: {} }],
    state: { query: 'TEST 手机', constraints: { category: '手机' }, history: [{ role: 'assistant', content: '找到两件商品。' }] },
    products: products.map(product => ({
      id: String(product.id), title: product.title, brand: product.brand, categories: ['手机'],
      price_cents: product.priceMinor, match_status: 'match', match_reasons: [],
      commerce: { product_id: String(product.id), purchasable: true, reason: '' },
    })),
  },
}

function proposal(action: Checkout['proposal']['action'], title: string): Checkout {
  return {
    pending: false,
    proposal: {
      action, confirmationId: 'cfm-fixture-' + action, expiresAt: '2099-01-01T00:00:00Z',
      preview: { title, quantity: 1, payableMinor: 99000, currency: 'CNY' },
    },
    outcome: null,
  }
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`transaction traces stay inside the confirmation drawer at ${viewport.width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport)
    let state: Workspace = { conversationId: 'a'.repeat(32), messages: [], cards: [], selection: null, checkout: null }
    let account: 'trace-test' | 'next-test' | null = 'trace-test'
    const operations: string[] = []
    const traceReads: string[] = []
    const faults: string[] = []
    page.on('pageerror', error => faults.push(error.message))

    await page.route('**/api/**', async route => {
      const request = route.request()
      const path = new URL(request.url()).pathname.replace(/^\/api\/(commerce-demo|browser)/, '')
      const json = (value: unknown, ticket?: string) => route.fulfill({
        json: value, headers: ticket ? { 'X-Backend-Trace-Ticket': ticket } : undefined,
      })
      if (path === '/me') return account
        ? json({ authenticated: true, username: account, csrfToken: account + '-csrf' })
        : route.fulfill({ status: 401, json: { detail: 'authentication required' } })
      if (path === '/capability') return json({ enabled: true, paymentSimulationEnabled: true })
      if (path === '/transactions/dismiss') { state = { ...state, checkout: null }; return json({}) }
      if (path === '/transactions/current') return json({ checkout: state.checkout })
      if (path === '/search-agent-v2/product-history/test-task') return json({ batches: [] })
      if (path === '/workspace') return json(state)
      if (path === '/workspace/favorites') return json({ products: [] }, 'favorites-fixture')
      if (path === '/search-agent-v2/state') return json(snapshot)
      if (path === '/search-agent-v2/conversations') return json({ conversations: [] })
      if (path === '/search-agent-v2/replays') return json({ cases: [] })
      if (path === '/search-agent-v2/model-readiness') return json({ status: 'ready', ready: true, modelLoads: {} })
      if (path === '/logout') {
        account = null
        state = { ...state, selection: null, checkout: null }
        return json({ authenticated: false })
      }
      if (path === '/login') {
        account = 'next-test'
        state = { ...state, selection: { product: products[1], quantity: 1 } }
        return json({ authenticated: true, username: account, csrfToken: account + '-csrf' })
      }
      if (path.startsWith('/backend-traces/')) {
        const ticket = path.split('/').at(-1)!
        traceReads.push(ticket)
        expect(request.method()).toBe('GET')
        expect(request.headers()['x-csrf-token']).toBe('trace-test-csrf')
        expect(request.headers()['x-backend-observe']).toBeUndefined()
        return json({ scope: '离线验证记录', calls: [{
          path: ticket === 'preview-fixture' ? '/api/orders/preview' : '/api/orders/:id',
          method: ticket === 'preview-fixture' ? 'POST' : 'GET',
          status: 200,
          traceId: ticket,
          detail: { droppedEvents: 0, events: [
            { kind: 'sql', name: 'InventoryMapper.findStock [SELECT]', outcome: 'executed',
              durationMs: 2, affectedRows: 1, input: { sql: 'SELECT available_quantity FROM inventory_stock WHERE product_id = ?' } },
          ] },
        }] })
      }
      expect(request.method()).toBe('POST')
      expect(request.headers()['x-backend-observe']).toBe('1')
      operations.push(path)
      if (path === '/search-agent-v2/selection') {
        const product = products.find(product => String(product.id) === request.postDataJSON().docid)!
        state = { ...state, selection: { product, quantity: 1 }, checkout: null }
        return json(state, `selection-${product.id}-fixture`)
      }
      if (path === '/orders/preview') {
        state = { ...state, checkout: proposal('create_order', state.selection!.product.title) }
        return json({ ...state.checkout!.proposal, preview: { ...state.checkout!.proposal.preview, itemId: state.selection!.product.id, unitPriceMinor: 99000 } }, 'preview-fixture')
      }
      if (path === '/transactions/confirm') {
        expect(request.postDataJSON()).toEqual({ confirmationId: 'cfm-fixture-create_order' })
        state = { ...state, checkout: { ...state.checkout!, pending: true, outcome: { status: 'unknown' } } }
        return json(state.checkout, 'confirm-fixture')
      }
      if (path === '/transactions/reconcile') {
        expect(request.postDataJSON()).toEqual({ confirmationId: 'cfm-fixture-create_order' })
        state = { ...state, checkout: { ...state.checkout!, pending: false, outcome: { result: { id: 'test-order' } } } }
        return json(state.checkout, 'reconcile-fixture')
      }
      if (path === '/transactions/payment-preview') {
        expect(request.postDataJSON()).toEqual({ orderId: 'test-order' })
        state = { ...state, checkout: proposal('create_payment', state.selection!.product.title) }
        return json(state.checkout, 'payment-preview-fixture')
      }
      return route.fulfill({ status: 404, json: { detail: '测试未提供该路由' } })
    })

    await page.goto('/#guide')
    const query = page.locator('.sa-v2-current-query')
    const current = query.locator('dd').first()
    const actual = query.getByRole('list', { name: '本轮实际检索 Query' })
    await expect(query.getByText('当前 Query', { exact: true })).toBeVisible()
    await expect(current).toHaveText('TEST 手机')
    await expect(actual.getByRole('listitem')).toHaveText(['TEST 手机', 'TEST 手机 续航'])
    await page.getByRole('button', { name: '已记住 1 项需求' }).click()
    await expect(page.getByText('当前需求', { exact: true })).toBeVisible()
    const visible = await actual.getByRole('listitem').evaluateAll((items) => items.map((item) => {
      const row = item.getBoundingClientRect()
      const container = item.closest('dd')!.getBoundingClientRect()
      return row.top >= Math.max(0, container.top) && row.bottom <= Math.min(window.innerHeight, container.bottom)
    }))
    expect(visible).toEqual([true, true])
    const drawer = page.getByRole('dialog', { name: '商品与交易', exact: true })
    const summary = drawer.getByText('本次交易 Java 调用', { exact: true })
    const panel = drawer.getByRole('region', { name: '本次交易 Java 执行详情' })
    const buy = page.getByRole('button', { name: '选择并购买', exact: true })
    await buy.first().click()
    await drawer.getByRole('button', { name: '预览订单' }).click()
    await expect(drawer.getByRole('heading', { name: '确认这次选择' })).toBeVisible()
    await summary.click()
    await expect(panel.getByRole('button', { name: /预览订单/ })).toHaveAttribute('aria-pressed', 'true')
    await expect(panel.getByRole('heading', { name: '试算本单金额与购买数量' })).toBeVisible()
    await expect(panel.getByRole('button', { name: /选择商品/ })).toBeVisible()
    await expect(panel.getByRole('button', { name: /收藏/ })).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: '确认下单', exact: true })).toBeEnabled()
    await expect.poll(() => traceReads).toContain('preview-fixture')
    expect(operations).toEqual(['/search-agent-v2/selection', '/orders/preview'])
    await expect(panel.locator('.learning-mermaid svg')).toBeVisible()
    await drawer.evaluate(element => { element.scrollTop = 0 })
    await page.screenshot({ path: testInfo.outputPath('trade-java-trace.png') })
    await panel.getByText('查看这一步的代码和参数', { exact: true }).click()
    await expect(panel.getByText('SELECT available_quantity FROM inventory_stock WHERE product_id = ?', { exact: false })).toBeVisible()
    expect(await drawer.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)

    await summary.click()
    await drawer.getByRole('button', { name: '确认下单', exact: true }).click()
    await expect(drawer.getByRole('button', { name: '确认下单', exact: true })).toHaveCount(0)
    await summary.click()
    await expect(panel.getByRole('button', { name: /确认交易/ })).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => traceReads).toContain('confirm-fixture')
    await expect.poll(() => operations).toContain('/transactions/reconcile')
    await drawer.getByRole('button', { name: '去支付', exact: true }).click()
    await expect(drawer.getByRole('heading', { name: '确认支付', exact: true })).toBeVisible()
    await summary.click()
    await expect(panel.getByRole('button', { name: /预览支付/ })).toHaveAttribute('aria-pressed', 'true')
    await expect(panel.getByRole('button', { name: /确认交易/ })).toBeVisible()
    await expect.poll(() => traceReads).toContain('payment-preview-fixture')
    expect(operations).toEqual([
      '/search-agent-v2/selection', '/orders/preview', '/transactions/confirm', '/transactions/reconcile', '/transactions/payment-preview',
    ])
    await page.keyboard.press('Escape')
    await expect(drawer).toBeHidden()
    await buy.nth(1).click()
    await summary.click()
    await expect(panel.getByRole('button', { name: /选择商品/ })).toBeVisible()
    await expect(panel.getByRole('button', { name: /预览订单|确认交易|回查原交易|预览支付/ })).toHaveCount(0)
    expect(operations.at(-1)).toBe('/search-agent-v2/selection')

    if (viewport.width === 1440) {
      await panel.getByRole('checkbox', { name: '记录 Java 后端执行详情' }).uncheck()
      await page.keyboard.press('Escape')
      await page.getByRole('button', { name: '打开商品与交易' }).click()
      await summary.click()
      await expect(panel.getByRole('checkbox', { name: '记录 Java 后端执行详情' })).not.toBeChecked()
      await panel.getByRole('checkbox', { name: '记录 Java 后端执行详情' }).check()
      await page.keyboard.press('Escape')
      await buy.nth(1).click()
      await summary.click()
      await expect(panel.getByRole('button', { name: /选择商品/ })).toBeVisible()
      await page.keyboard.press('Escape')

      await page.getByRole('button', { name: '退出登录' }).click()
      await page.getByRole('button', { name: '登录 / 注册', exact: true }).click()
      const login = page.getByRole('dialog', { name: '登录账户', exact: true })
      await login.getByLabel('用户名', { exact: true }).fill('next-test')
      await login.getByLabel('密码', { exact: true }).fill('fixture-password')
      await login.getByRole('button', { name: '登录账户', exact: true }).click()
      await page.getByRole('button', { name: '打开商品与交易' }).click()
      await summary.click()
      await expect(panel.getByText('当前页面还没有这次交易的调用记录。')).toBeVisible()
      await expect(panel.getByRole('button', { name: /选择商品/ })).toHaveCount(0)
      expect(operations).toEqual([
        '/search-agent-v2/selection', '/orders/preview', '/transactions/confirm', '/transactions/reconcile',
        '/transactions/payment-preview', '/search-agent-v2/selection', '/search-agent-v2/selection',
      ])
    }
    expect(faults).toEqual([])
  })
}
