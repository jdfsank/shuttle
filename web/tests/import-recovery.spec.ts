import { expect, test } from '@playwright/test'

test('retries the edited import and keeps list errors separate', async ({ page }) => {
  const repo = { id: 'sample', name: 'sample', url: 'https://github.com/example/sample', branch: 'dev', commit: '12345678' }
  const posts: { url: string; branch: string }[] = []
  let imported = false
  let listUnavailable = true
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/repos' && route.request().method() === 'POST') {
      posts.push(route.request().postDataJSON())
      if (posts.length === 1)
        return route.fulfill({ status: 400, json: { detail: '请使用 GitHub 仓库的 HTTPS 地址。' } })
      imported = true
      return route.fulfill({ status: 201, json: repo })
    }
    if (path === '/api/repos') {
      if (listUnavailable) return route.fulfill({ status: 503, json: { detail: '服务暂不可用' } })
      return route.fulfill({ json: imported ? [repo] : [] })
    }
    if (path === '/api/tasks')
      return route.fulfill({ json: { items: [], total: 0, page: 1, page_size: 8 } })
    if (path.endsWith('/graph')) return route.fulfill({ json: { nodes: [], edges: [] } })
    if (path === '/api/health') {
      const ready = { ok: true, message: '就绪' }
      return route.fulfill({ json: { sdk: ready, docker: ready, github: ready } })
    }
    return route.fulfill({ status: 404, json: { detail: '未找到' } })
  })
  await page.goto('/')
  const url = page.getByRole('textbox', { name: '仓库地址' })
  await url.fill('git@github.com:example/sample.git')
  await page.getByRole('button', { name: '拉取并分析' }).click()
  await expect(url).toBeFocused()
  await expect(page.locator('#import-error')).toContainText('HTTPS')
  listUnavailable = false
  await page.getByRole('button', { name: '重新加载列表' }).click()
  await expect(page.getByRole('button', { name: '重新加载列表' })).toHaveCount(0)
  await expect(page.locator('#import-error')).toBeVisible()
  await url.fill(repo.url)
  await page.getByPlaceholder('默认分支').fill('dev')
  const retry = page.getByRole('button', { name: '重试', exact: true })
  await retry.evaluate((button: HTMLButtonElement) => { button.click(); button.click() })
  await expect(page.getByRole('heading', { name: 'sample' })).toBeVisible()
  expect(posts).toEqual([{ url: 'git@github.com:example/sample.git', branch: '' }, { url: repo.url, branch: 'dev' }])
})
