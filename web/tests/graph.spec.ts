import { expect, test, type Page } from '@playwright/test'

const repo = {
  id: 'graph-fixture',
  url: 'https://github.com/fixture/graph',
  branch: 'main',
  commit: 'abc123456789',
  name: 'fixture/graph',
}

const graph = {
  nodes: [
    {
      id: 'frontend/alpha/App.tsx',
      label: 'App',
      kind: 'module',
      path: 'frontend/alpha/App.tsx',
      line: 2,
    },
    {
      id: 'frontend/beta/App.tsx',
      label: 'App',
      kind: 'module',
      path: 'frontend/beta/App.tsx',
      line: 3,
    },
    {
      id: 'route:/api/users',
      label: '/api/users',
      kind: 'endpoint',
      path: '',
      line: 0,
    },
    {
      id: 'handler:backend/users.py:list_users',
      label: 'list_users',
      kind: 'handler',
      path: 'backend/users.py',
      line: 12,
    },
  ],
  edges: [
    {
      source: 'frontend/alpha/App.tsx',
      target: 'route:/api/users',
      kind: 'calls_api',
      confidence: 'high',
      path: 'frontend/alpha/App.tsx',
      line: 8,
    },
    {
      source: 'route:/api/users',
      target: 'handler:backend/users.py:list_users',
      kind: 'handles_GET',
      confidence: 'medium',
      path: 'backend/routes.py',
      line: 22,
    },
  ],
}

async function openGraph(page: Page, data = graph) {
  let imported = false
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/api', '')
    const json = (value: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(value),
      })

    if (path === '/health')
      return json({
        sdk: { ok: true, message: 'ready' },
        docker: { ok: true, message: 'ready' },
        github: { ok: true, message: 'ready' },
      })
    if (path === '/repos' && request.method() === 'GET')
      return json(imported ? [repo] : [])
    if (path === '/repos' && request.method() === 'POST') {
      imported = true
      return json(repo, 201)
    }
    if (path === `/repos/${repo.id}/graph`) return json(data)
    if (path === `/repos/${repo.id}/source`) {
      const sourcePath = url.searchParams.get('path') ?? ''
      const line = Number(url.searchParams.get('line') ?? 1)
      return json({
        path: sourcePath,
        start_line: 1,
        content: Array.from({ length: Math.max(line, 3) }, (_, index) =>
          sourcePath === 'backend/users.py' && index === 11
            ? 'def list_users(request):'
            : sourcePath === 'backend/routes.py' && index === 21
              ? "router.get('/api/users', list_users)"
              : sourcePath.includes('App.tsx') && index === 7
                ? 'return fetch("/api/users")'
                : `line ${index + 1}`,
        ).join('\n'),
      })
    }
    if (path === '/tasks' && request.method() === 'GET')
      return json({ items: [], total: 0, page: 1, page_size: 8 })
    return json({ detail: `unmocked ${request.method()} ${path}` }, 404)
  })

  await page.goto('/')
  await page.getByRole('button', { name: /拉取并分析/ }).click()
  await expect(page.getByRole('heading', { name: 'fixture/graph' })).toBeVisible()
  await expect(page.locator('.graph-node')).toHaveCount(4)
}

test('distinguishes same-label modules and opens edge evidence and endpoints', async ({
  page,
}) => {
  await openGraph(page)

  const modules = page.locator('.graph-node-path', {
    hasText: 'frontend/',
  })
  await expect(modules).toHaveCount(2)
  await expect(modules.nth(0)).toContainText('frontend/alpha/App.tsx')
  await expect(modules.nth(1)).toContainText('frontend/beta/App.tsx')

  await page.locator('.graph-node-label', { hasText: '/api/users' }).click()
  await expect(page.locator('.source-title small')).toHaveText('无直接源码位置')
  await expect(page.getByText('节点关联关系')).toBeVisible()
  await page.getByRole('button', { name: '定位关系证据' }).first().click()
  await expect(page.getByText('calls_api 关系证据')).toBeVisible()

  await page.locator('.react-flow__edge[data-id="graph-edge-0"]').click()
  await expect(page.getByText('calls_api 关系证据')).toBeVisible()
  await expect(page.locator('.source-code .highlight-line')).toContainText(
    'return fetch("/api/users")',
  )
  await expect(page.locator('.graph-edge-details')).toContainText(
    'high 置信度',
  )

  await page.locator('.react-flow__edge[data-id="graph-edge-1"]').click()
  await expect(page.getByText('handles_GET 关系证据')).toBeVisible()
  await expect(page.locator('.source-code .highlight-line')).toContainText(
    "router.get('/api/users', list_users)",
  )
  await page.getByRole('button', { name: '打开关系终点' }).click()
  await expect(page.locator('.source-title small')).toHaveText(
    'backend/users.py:12',
  )
  await expect(page.locator('.source-code .highlight-line')).toContainText(
    'def list_users(request):',
  )
})


test('uncertain runtime methods are labelled and still link to handler source', async ({ page }) => {
  const potential = { ...graph.edges[1], kind: 'possible_handles_GET',
    confidence: 'low', path: 'backend/users.py', line: 12 }
  await openGraph(page, { ...graph, edges: [graph.edges[0], potential] })
  await page.locator('.graph-node-label', { hasText: '/api/users' }).click()
  const relation = page.getByRole('group', { name: 'GET 处理函数 · 待运行时确认', exact: true })
  await relation.getByRole('button', { name: '定位关系证据' }).click()
  await expect(page.locator('.graph-edge-details')).toContainText('GET 处理函数 · 待运行时确认')
  await expect(page.locator('.source-code .highlight-line')).toContainText('def list_users(request):')
})
