import { expect, test } from '@playwright/test'

test('current deployment preserves multi-turn query, purchase cards and diagnostics', async ({ page }) => {
  test.skip(process.env.RUN_REFACTOR_ACCEPTANCE !== '1', 'Explicit live acceptance only')
  test.setTimeout(120000)
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/#guide')
  const composer = page.getByPlaceholder('描述你的购物需求，或继续比较商品…')
  for (const message of ['华为手机', '要适合打游戏的', '不要二手的']) {
    await expect(composer).toBeEnabled()
    await composer.fill(message)
    await page.getByRole('button', { name: '发送', exact: true }).click()
    await expect(page.locator('.sa-v2-message.user').last()).toContainText(message)
    await expect(page.getByRole('button', { name: '取消本轮', exact: true })).toHaveCount(0, { timeout: 45000 })
  }
  const cards = page.locator('.sa-v2-products article')
  expect(await cards.count()).toBeGreaterThan(1)
  await page.getByRole('button', { name: '已记住 3 项需求', exact: true }).click()
  await expect(page.getByText('仅全新', { exact: true })).toBeVisible()
  await expect(page.locator('dl').filter({ hasText: '当前 Query' })).toContainText('华为手机')
  await expect(page.locator('dl').filter({ hasText: '本轮实际检索' })).toContainText(/华为|复用/)
  await expect(cards.first().getByRole('button', { name: '选择并购买', exact: true })).toBeEnabled()
  await page.screenshot({ path: 'D:/agent-refactor-20261113/live-desktop.png', fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
  await expect(page.getByText('本轮检索与报价', { exact: false })).toHaveCount(0)
  await page.locator('.agent-inspector > summary').click()
  await expect(page.getByRole('heading', { name: '本轮 Agent Loop' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  await page.screenshot({ path: 'D:/agent-refactor-20261113/live-mobile.png', fullPage: true })
  expect(errors).toEqual([])
})
