import { expect, test } from '@playwright/test'

const repo = {
  id: 'repo-1',
  url: 'https://github.com/example/repo',
  branch: 'main',
  commit: 'a'.repeat(40),
  name: 'repo',
}

test('keeps a blocked goal without an approval marked as a draft', async ({
  page,
}) => {
  const task = {
    id: 'task-draft',
    repo_id: repo.id,
    request: '增加状态筛选',
    status: 'blocked',
    version: 2,
    goal: {
      goal: '增加状态筛选',
      acceptance: ['请求返回匹配的行'],
      non_goals: [],
      clarifications: [],
    },
    history: [],
    approvals: [],
    error: '服务已重启。可以从上一个确认点重试。',
  }

  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const pathname = url.pathname.replace('/api', '')
    const json = (value: unknown) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(value),
      })

    if (pathname === '/health')
      return json({
        sdk: { ok: true, message: '已就绪' },
        docker: { ok: true, message: '已就绪' },
        github: { ok: true, message: '已连接' },
      })
    if (pathname === '/repos') return json([repo])
    if (pathname === `/repos/${repo.id}/graph`)
      return json({ nodes: [], edges: [] })
    if (pathname === '/tasks')
      return json({ items: [task], total: 1, page: 1, page_size: 8 })
    if (pathname === `/tasks/${task.id}`) return json(task)
    return json({ detail: `unmocked ${request.method()} ${pathname}` })
  })

  await page.goto(`/?repo=${repo.id}&task=${task.id}`)
  await expect(page.getByText('目标草案')).toBeVisible()
  await expect(page.getByText('待确认')).toBeVisible()
  await expect(page.getByText('已确认的目标')).toHaveCount(0)
})
