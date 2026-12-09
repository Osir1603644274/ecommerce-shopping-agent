import { expect, test, type Page, type Route } from '@playwright/test'

const idle = { taskId: 'old', jobId: null, status: 'idle', events: [], result: null }
const running = { ...idle, jobId: 'job', status: 'running', message: '找保温杯' }
const done = { ...running, status: 'completed', result: {
  seconds: 1, products: [], trace: [], decision: { action: 'answer' },
  state: { query: '保温杯', constraints: {}, history: [{ role: 'assistant', content: '本轮已完成' }] },
} }

async function setup(page: Page, respond: (path: string, route: Route) => Promise<boolean>) {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.replace(/^\/api\/(browser|commerce-demo)/, '')
    if (await respond(path, route)) return
    const fixtures: Record<string, unknown> = {
      '/me': { authenticated: true, username: 'demo', csrfToken: 'csrf' },
      '/workspace': { conversationId: 'a'.repeat(32), messages: [], cards: [], checkout: null, selection: null },
      '/capability': { enabled: true, paymentSimulationEnabled: true },
      '/workspace/favorites': { products: [] }, '/transactions/current': { checkout: null },
      '/search-agent-v2/model-readiness': { status: 'ready' }, '/search-agent-v2/replays': { cases: [] },
      '/search-agent-v2/conversations': { conversations: [{ taskId: 'next', title: '切到另一段对话' }] },
    }
    await route.fulfill({ json: fixtures[path] ?? {} })
  })
  await page.goto('/#guide', { waitUntil: 'domcontentloaded' })
}

test('pause survives reload and resumes the original job without reposting', async ({ page }) => {
  let state = { ...running, canPause: true }
  const controls: string[] = []
  await setup(page, async (path, route) => {
    if (path.endsWith('/state')) await route.fulfill({ json: state })
    else if (path.endsWith('/events/job')) {
      if (controls.includes('/search-agent-v2/resume/job')) {
        await route.fulfill({ contentType: 'text/event-stream', body: 'event: settled\ndata: ' + JSON.stringify(done) + '\n\n' })
      } else await route.abort()
    } else if (path.endsWith('/pause/job') || path.endsWith('/resume/job') || path.endsWith('/turn')) {
      expect(route.request().method()).toBe('POST')
      controls.push(path)
      state = { ...state, status: path.endsWith('/pause/job') ? 'paused' : 'running' }
      await route.fulfill({ json: state })
    } else return false
    return true
  })
  await page.getByRole('button', { name: '暂停本轮' }).click()
  await expect(page.getByText(/已暂停，继续后/)).toBeVisible()
  await page.reload()
  await expect(page.getByRole('textbox', { name: '购物需求' })).toBeDisabled()
  await page.getByRole('button', { name: '继续本轮' }).click()
  await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
  expect(controls).toEqual(['/search-agent-v2/pause/job', '/search-agent-v2/resume/job'])
})

for (const fault of ['state-completed', 'reconnect', 'foreign-job'] as const) {
  test('recovers without resubmitting a turn: ' + fault, async ({ page }) => {
    let posts = 0, subscriptions = 0, recoveryReads = 0
    await setup(page, async (path, route) => {
      if (path === '/search-agent-v2/turn') {
        expect(route.request().method()).toBe('POST')
        posts++
        await route.fulfill({ json: running })
      } else if (path === '/search-agent-v2/state') {
        if (posts) recoveryReads++
        await route.fulfill({ json: !posts ? idle : fault === 'reconnect' ? running : done })
      } else if (path === '/search-agent-v2/events/job') {
        subscriptions++
        const frame = subscriptions > 1 ? 'event: settled\ndata: ' + JSON.stringify(done)
          : 'event: progress\ndata: ' + JSON.stringify({ jobId: fault === 'foreign-job' ? 'foreign' : 'job',
            events: [], draft: fault === 'foreign-job' ? '另一轮内容' : null })
        await route.fulfill({ contentType: 'text/event-stream', body: frame + '\n\n' })
      } else return false
      return true
    })
    const box = page.getByRole('textbox', { name: '购物需求' })
    await box.fill('找保温杯')
    await box.press('Enter')
    await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
    await expect(box).toBeEnabled()
    expect(posts).toBe(1)
    expect(recoveryReads).toBe(1)
    expect(subscriptions).toBe(fault === 'reconnect' ? 2 : 1)
  })
}

test('an older state response cannot replace an activated conversation', async ({ page }) => {
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  let initial = 0
  await setup(page, async (path, route) => {
    if (path === '/search-agent-v2/state') {
      initial++
      await held
      await route.fulfill({ json: idle })
    } else if (path === '/search-agent-v2/conversations/activate') {
      await route.fulfill({ json: { ...done, taskId: 'next' } })
    } else return false
    return true
  })
  await expect.poll(() => initial).toBe(1)
  await page.getByRole('button', { name: '切到另一段对话' }).click()
  await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
  const consumed = page.waitForResponse(r => r.url().endsWith('/search-agent-v2/state'))
  release()
  await (await consumed).finished()
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
})

test('a silent subscription times out and checks the original job', async ({ page }) => {
  await page.clock.install()
  let posts = 0, streams = 0, checks = 0
  let pending: Route | undefined
  await setup(page, async (path, route) => {
    if (path.endsWith('/turn')) {
      posts++
      await route.fulfill({ json: running })
    } else if (path.endsWith('/state')) {
      if (posts) checks++
      await route.fulfill({ json: posts ? done : idle })
    } else if (path.endsWith('/events/job')) {
      streams++
      pending = route // Hold the HTTP request before headers arrive.
    } else return false
    return true
  })
  const box = page.getByRole('textbox', { name: '购物需求' })
  await box.fill('找保温杯')
  await box.press('Enter')
  await expect.poll(() => streams).toBe(1)
  await page.clock.fastForward(36_000)
  await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
  expect({ posts, streams, checks }).toEqual({ posts: 1, streams: 1, checks: 1 })
  await pending?.abort().catch(() => {})
})

test('opening the orders page preserves an active guide subscription', async ({ page }) => {
  let posts = 0, subscriptions = 0
  let stream!: Route
  await setup(page, async (path, route) => {
    if (path.endsWith('/turn')) {
      posts++
      await route.fulfill({ json: running })
    } else if (path.endsWith('/state')) await route.fulfill({ json: idle })
    else if (path.endsWith('/events/job')) {
      subscriptions++
      stream = route
    } else if (path === '/orders/page') {
      expect(route.request().method()).toBe('GET')
      await route.fulfill({ json: { orders: [], hasMore: false, nextCursor: null } })
    } else return false
    return true
  })
  const box = page.getByRole('textbox', { name: '购物需求' })
  await box.fill('找保温杯')
  await box.press('Enter')
  await expect.poll(() => subscriptions).toBe(1)
  const menu = page.getByRole('navigation', { name: '主导航' })
  await menu.getByRole('button', { name: '我的订单' }).click()
  await expect(page.getByRole('heading', { name: '这里还没有订单' })).toBeVisible()
  await stream.fulfill({ contentType: 'text/event-stream', body: 'event: settled\ndata: ' + JSON.stringify(done) + '\n\n' })
  await menu.getByRole('button', { name: 'AI 导购' }).click()
  await expect(page.getByText('本轮已完成', { exact: true })).toBeVisible()
  expect({ posts, subscriptions }).toEqual({ posts: 1, subscriptions: 1 })
})
