import { expect, test } from '@playwright/test'

const selectedRepo = {
  id: 'repo-selected',
  url: 'https://github.com/example/selected',
  branch: 'main',
  commit: '1'.repeat(40),
  name: 'selected',
}

const taskRepo = {
  id: 'repo-task',
  url: 'https://github.com/example/feature',
  branch: 'release/next',
  commit: '2'.repeat(40),
  name: 'feature',
}

test('shows the task repository, confirmed answers, and refreshed publish round', async ({
  page,
}) => {
  let task: Record<string, any> = {
    id: 'task-publish',
    repo_id: taskRepo.id,
    request: '更新状态处理',
    status: 'ready',
    version: 20,
    base: '3'.repeat(40),
    candidate: '4'.repeat(40),
    goal: {
      goal: '更新状态处理',
      acceptance: ['状态值为 ready'],
      non_goals: [],
      clarifications: [{ question: '使用哪个状态？', answer: 'ready' }],
    },
    plan: { scope: ['app.py'], constraints: [], checks: [] },
    history: [
      {
        round: 2,
        candidate: '4'.repeat(40),
        summary: '更新状态值',
        review: { findings: [] },
        checks: [],
      },
    ],
    diff: '+status = ready',
    publish_reconfirmation: {
      reason: 'base_advanced',
      previous_base: '1'.repeat(40),
      base: '3'.repeat(40),
      validated_round: 2,
    },
  }

  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const pathname = url.pathname.replace('/api', '')
    const json = (value: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(value),
      })

    if (pathname === '/health')
      return json({
        sdk: { ok: true, message: '已就绪' },
        docker: { ok: true, message: '已就绪' },
        github: { ok: true, message: '已连接' },
      })
    if (pathname === '/repos') return json([selectedRepo, taskRepo])
    if (pathname === `/repos/${selectedRepo.id}/graph`)
      return json({ nodes: [], edges: [] })
    if (pathname === '/tasks')
      return json({ items: [task], total: 1, page: 1, page_size: 8 })
    if (pathname === `/tasks/${task.id}` && request.method() === 'GET')
      return json(task)
    if (pathname === `/tasks/${task.id}/publish` && request.method() === 'POST') {
      task = {
        ...task,
        status: 'published',
        version: task.version + 1,
        pr_url: 'https://github.com/example/feature/pull/12',
      }
      return json(task)
    }
    return json({ detail: `unmocked ${request.method()} ${pathname}` }, 404)
  })

  await page.goto(`/?repo=${selectedRepo.id}&task=task-publish`)
  await expect(page.getByText('ready', { exact: true })).toBeVisible()
  await expect(page.getByText(taskRepo.url)).toBeVisible()
  await expect(page.getByText(taskRepo.branch)).toBeVisible()
  await expect(page.locator('.publish-details dd').nth(2)).toHaveText(
    '4'.repeat(40),
  )
  await expect(page.getByText('使用哪个状态？')).toBeVisible()
  await expect(page.getByText('目标分支在上次确认后前移')).toBeVisible()
  await expect(page.getByText(/第 2 轮/)).toBeVisible()

  await page.getByRole('button', { name: '创建草稿 PR' }).click()
  await expect(
    page.getByRole('link', { name: /打开 GitHub 拉取请求/ }),
  ).toHaveAttribute('href', 'https://github.com/example/feature/pull/12')
  await expect(page.locator('.publish-reconfirmation')).toContainText('已确认并创建草稿 PR')
  await expect(page.locator('.publish-reconfirmation')).not.toContainText('请检查差异后再次确认')
  await expect(page.getByRole('button', { name: '创建草稿 PR' })).toHaveCount(0)
})
