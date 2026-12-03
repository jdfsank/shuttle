import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { mkdirSync } from 'node:fs'

const repo = {
  id: 'repo-1',
  url: 'https://github.com/jdfsank/shuttle',
  branch: 'main',
  commit: 'abcde1234567',
  name: 'shuttle',
}
const graph = {
  nodes: [
    {
      id: 'app',
      label: 'Application',
      kind: 'entry',
      path: 'src/main.py',
      line: 1,
    },
    {
      id: 'router',
      label: 'Request Router',
      kind: 'module',
      path: 'src/router.py',
      line: 18,
    },
  ],
  edges: [
    {
      source: 'app',
      target: 'router',
      kind: 'imports',
      confidence: 0.98,
      path: 'src/main.py',
      line: 4,
    },
  ],
}

async function mockApi(page: Page) {
  let currentRepo: typeof repo | null = null
  let task: Record<string, any> | null = null
  let goalConfirmed = false
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const pathname = url.pathname.replace('/api', '')
    const method = request.method()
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
    if (pathname === '/repos' && method === 'GET')
      return json(currentRepo ? [currentRepo] : [])
    if (pathname === '/repos' && method === 'POST') {
      currentRepo = repo
      return json(repo)
    }
    if (pathname === `/repos/${repo.id}/graph`) return json(graph)
    if (pathname === `/repos/${repo.id}/source`)
      return json({
        path: 'src/main.py',
        content: 'from router import dispatch\n\ndef main():\n    dispatch()',
        start_line: 1,
      })
    if (pathname === '/tasks' && method === 'GET')
      return json({
        items: task ? [task] : [],
        total: task ? 1 : 0,
        page: Number(url.searchParams.get('page') ?? 1),
        page_size: 8,
      })
    if (pathname === '/tasks' && method === 'POST') {
      task = {
        id: 'task-1',
        repo_id: repo.id,
        request: request.postDataJSON().request,
        status: 'awaiting_goal',
        version: 1,
        goal: {
          goal: '为 HTTP 请求增加有界重试。',
          acceptance: ['临时网络错误最多重试 3 次。'],
          non_goals: [],
          clarifications: [{ question: '是否覆盖所有请求类型？', answer: '' }],
        },
        history: [],
        node_id: 'router',
      }
      goalConfirmed = false
      return json(task, 201)
    }
    if (pathname === '/tasks/task-1/events')
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: '',
      })
    if (pathname === '/tasks/task-1' && method === 'GET') return json(task)
    if (pathname === '/tasks/task-1/goal' && method === 'POST') {
      goalConfirmed = true
      task = {
        ...task,
        status: 'awaiting_plan',
        version: 2,
        goal: request.postDataJSON().goal,
        plan: {
          scope: ['src/router.py'],
          constraints: ['保留现有公开 API'],
          checks: [
            {
              name: '单元测试',
              profile: 'python',
              strategy: '完整测试套件',
              command: 'uv run pytest',
              acceptance: [1],
              environment: { python_version: '3.12', database: 'postgres' },
            },
          ],
        },
      }
      return json(task)
    }
    if (pathname === '/tasks/task-1/plan' && method === 'POST') {
      task = {
        ...task,
        plan: request.postDataJSON().plan,
        status: 'ready',
        version: task.version + 1,
        history: [
          {
            round: 1,
            candidate: '实现候选 A',
            summary: '重试逻辑通过验证。',
            review: { findings: [] },
            checks: [
              {
                ...request.postDataJSON().plan.checks[0],
                status: 'passed',
                log: '12 passed',
                artifacts: [
                  {
                    name: '测试报告',
                    url: '/api/tasks/task-1/artifacts/report.html',
                  },
                ],
              },
            ],
          },
        ],
        diff: 'diff --git a/src/router.py b/src/router.py\n+    retry_count = 3',
      }
      return json(task)
    }
    if (pathname === '/tasks/task-1/revise-plan' && method === 'POST') {
      task = { ...task, status: 'awaiting_plan', version: task.version + 1 }
      return json(task)
    }
    if (pathname === '/tasks/task-1/publish' && method === 'POST') {
      task = {
        ...task,
        status: 'published',
        version: task.version + 1,
        pr_url: 'https://github.com/jdfsank/shuttle/pull/42',
      }
      return json(task)
    }
    if (pathname === '/tasks/task-1/retry' && method === 'POST')
      return json(task)
    return json({ detail: `unmocked ${method} ${pathname}` }, 404)
  })
  return { getGoalConfirmed: () => goalConfirmed }
}

test('supports import, source inspection, both confirmations, evidence, and PR review', async ({
  page,
}, testInfo: TestInfo) => {
  await mockApi(page)
  await page.goto('/')
  const capture = process.env.SHUTTLE_CAPTURE_SCREENSHOTS === 'true'
  const captureScreen = async (name: string) => {
    if (!capture) return
    mkdirSync('test-results/visual', { recursive: true })
    await page.screenshot({
      path: `test-results/visual/${testInfo.project.name}-${name}.png`,
      fullPage: name === 'repository',
    })
  }

  await expect(
    page.getByRole('heading', { name: '让代码库变得 可读、可验证。' }),
  ).toBeVisible()
  await expect(page.getByLabel('仓库地址')).toHaveValue(
    'https://github.com/jdfsank/shuttle',
  )
  await page.getByRole('button', { name: /拉取并分析/ }).click()
  await expect(page.getByRole('heading', { name: 'shuttle' })).toBeVisible()
  await expect(page.locator('.graph-node')).toHaveCount(2)
  await captureScreen('repository')

  await page.getByText('Application', { exact: true }).click()
  await expect(page.getByText('from router import dispatch')).toBeVisible()
  await page.getByRole('button', { name: /基于此文件提需求/ }).click()
  await page.getByLabel('修改需求').fill('为 HTTP 请求增加有界重试。')
  await page.getByRole('button', { name: /开始目标对齐/ }).click()
  await expect(page.getByRole('heading', { name: '确认目标' })).toBeVisible()
  await expect(page.locator('.task-node-reference code')).toHaveText('router')
  await page.getByRole('button', { name: '确认目标', exact: true }).click()
  await expect(
    page.getByText('请先回答所有澄清问题，再确认目标。'),
  ).toBeVisible()
  await page.getByLabel('需要确认').fill('仅覆盖幂等读取请求。')
  await page.getByLabel('本次不包含').fill('不调整公开 API。')
  await page.getByRole('button', { name: '确认目标', exact: true }).click()
  await expect(
    page.getByRole('heading', { name: '确认执行方案' }),
  ).toBeVisible()
  await expect(page.getByText('python · 完整测试套件')).toBeVisible()
  await expect(page.getByText('Python 3.12')).toBeVisible()
  await captureScreen('plan')
  await page
    .getByLabel('验证项配置 JSON')
    .fill(
      JSON.stringify(
        [
          {
            name: '集成回归',
            profile: 'python',
            strategy: '回归测试',
            command: 'uv run pytest tests/test_retry.py',
            setup_command: 'uv sync',
            acceptance: [1],
            environment: { python_version: '3.11', database: 'sqlite' },
            timeout_seconds: 120,
          },
        ],
        null,
        2,
      ),
    )
  await page.getByRole('button', { name: /确认方案并执行/ }).click()
  await expect(page.getByText('执行范围与验证计划')).toBeVisible()
  await expect(page.getByText('重试逻辑通过验证。')).toBeVisible()
  await page.getByRole('button', { name: /代码差异/ }).click()
  await expect(page.getByText('+    retry_count = 3')).toBeVisible()
  await page.getByRole('button', { name: /检查与审阅/ }).click()
  await page.locator('.check-row summary').click()
  await expect(page.locator('.check-name')).toHaveText('集成回归')
  await expect(page.locator('.check-detail .environment-labels')).toContainText(
    'Python 3.11',
  )
  await expect(page.getByText('12 passed')).toBeVisible()
  await expect(page.getByRole('link', { name: /测试报告/ })).toHaveAttribute(
    'href',
    '/api/tasks/task-1/artifacts/report.html',
  )
  await captureScreen('evidence')
  await page.getByRole('button', { name: /调整验证与执行方案/ }).click()
  await expect(
    page.getByRole('heading', { name: '确认执行方案' }),
  ).toBeVisible()
  await page.getByRole('button', { name: /确认方案并执行/ }).click()
  await expect(page.getByText('重试逻辑通过验证。')).toBeVisible()
  await page.getByRole('button', { name: '创建草稿 PR' }).click()
  await expect(
    page.getByRole('link', { name: /打开 GitHub 拉取请求/ }),
  ).toHaveAttribute('href', 'https://github.com/jdfsank/shuttle/pull/42')
})

test('mobile keeps the empty state usable without horizontal overflow', async ({
  page,
  isMobile,
}) => {
  test.skip(!isMobile, 'responsive layout is exercised on the mobile project')
  await mockApi(page)
  await page.goto('/')
  await expect(
    page.getByRole('heading', { name: '让代码库变得 可读、可验证。' }),
  ).toBeVisible()
  await expect(page.getByLabel('仓库地址')).toBeVisible()
  await expect(page.getByRole('button', { name: /拉取并分析/ })).toBeEnabled()
  const dimensions = await page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
  }))
  expect(dimensions.width).toBeLessThanOrEqual(dimensions.viewport)
})

test('mobile graph and task detail fit the viewport after repository import', async ({
  page,
  isMobile,
}) => {
  test.skip(!isMobile, 'responsive layout is exercised on the mobile project')
  await mockApi(page)
  await page.goto('/')
  await page.getByRole('button', { name: /拉取并分析/ }).click()
  await expect(page.getByRole('heading', { name: 'shuttle' })).toBeVisible()
  await expect(page.getByLabel('仓库架构依赖关系图')).toBeVisible()
  const dimensions = await page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    viewport: window.innerWidth,
  }))
  expect(dimensions.width).toBeLessThanOrEqual(dimensions.viewport)
})

test('a repository with no graph nodes still allows a task to be created', async ({
  page,
  isMobile,
}) => {
  test.skip(
    isMobile,
    'empty graph task creation is exercised on the desktop project',
  )
  await mockApi(page)
  await page.route('**/api/repos/repo-1/graph', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ nodes: [], edges: [] }),
    }),
  )
  await page.goto('/')
  await page.getByRole('button', { name: /拉取并分析/ }).click()
  await expect(page.getByText('这个仓库还没有可展示的依赖关系。')).toBeVisible()
  await expect(page.getByLabel('修改需求')).toBeEnabled()
  await page.getByLabel('修改需求').fill('在仓库中初始化一个 README。')
  await expect(page.getByRole('button', { name: /开始目标对齐/ })).toBeEnabled()
})

test('task filters and pagination survive URL reloads', async ({ page }) => {
  await mockApi(page)
  await page.route('**/api/tasks?*', async (route) => {
    const url = new URL(route.request().url())
    const currentPage = Number(url.searchParams.get('page') ?? 1)
    const items = [
      {
        id: `task-${currentPage}`,
        repo_id: repo.id,
        request: `第 ${currentPage} 页的任务`,
        status: 'blocked',
        version: 1,
        history: [],
      },
    ]
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        items,
        total: 24,
        page: currentPage,
        page_size: 8,
      }),
    })
  })
  await page.goto('/?status=blocked&page=2')
  await expect(page.getByLabel('按任务状态筛选')).toHaveValue('blocked')
  await expect(page.getByText('第 2 页的任务')).toBeVisible()
  await expect(page.getByText('第 2 页，共 3 页')).toBeVisible()
  await page.getByLabel('下一页').click()
  await expect(page.getByText('第 3 页的任务')).toBeVisible()
  await expect(page).toHaveURL(/status=blocked&page=3/)
  await page.reload()
  await expect(page.getByLabel('按任务状态筛选')).toHaveValue('blocked')
  await expect(page.getByText('第 3 页，共 3 页')).toBeVisible()
})
