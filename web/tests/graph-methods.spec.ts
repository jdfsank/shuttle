import { expect, test, type Page } from '@playwright/test'

const repo = {
  id: 'method-fixture',
  url: 'https://github.com/fixture/methods',
  branch: 'main',
  commit: '123456789abc',
  name: 'fixture/methods',
}

const graph = {
  nodes: [
    {
      id: 'frontend/items.tsx',
      label: 'items.tsx',
      kind: 'module',
      path: 'frontend/items.tsx',
      line: 1,
    },
    {
      id: 'route:/api/items',
      label: '/api/items',
      kind: 'endpoint',
      path: '',
      line: 0,
    },
    ...['getItems', 'createItem', 'anyItem'].map((label) => ({
      id: `handler:backend/items.py:${label}`,
      label,
      kind: 'handler',
      path: 'backend/items.py',
      line: label === 'getItems' ? 10 : label === 'createItem' ? 20 : 30,
    })),
  ],
  edges: [
    {
      source: 'frontend/items.tsx',
      target: 'route:/api/items',
      kind: 'calls_api',
      confidence: 'high',
      path: 'frontend/items.tsx',
      line: 1,
      pattern: '/api/items',
      request_method: 'GET',
    },
    {
      source: 'frontend/items.tsx',
      target: 'route:/api/items',
      kind: 'calls_api',
      confidence: 'high',
      path: 'frontend/items.tsx',
      line: 2,
      pattern: '/api/items',
      request_method: 'POST',
    },
    {
      source: 'frontend/items.tsx',
      target: 'route:/api/items',
      kind: 'calls_api',
      confidence: 'high',
      path: 'frontend/items.tsx',
      line: 3,
      pattern: '/api/items',
    },
    ...[
      ['GET', 'getItems', 10],
      ['POST', 'createItem', 20],
      ['ANY', 'anyItem', 30],
    ].map(([method, handler, line]) => ({
      source: 'route:/api/items',
      target: `handler:backend/items.py:${handler}`,
      kind: method === 'POST' ? 'possible_handles_POST' : `handles_${method}`,
      confidence: 'high',
      path: 'backend/routes.py',
      line,
      pattern: '/api/items',
    })),
  ],
}

async function openGraph(page: Page) {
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
    if (path === `/repos/${repo.id}/graph`) return json(graph)
    if (path.startsWith(`/repos/${repo.id}/source`))
      return json({ path: '', start_line: 1, content: '' })
    if (path === '/tasks' && request.method() === 'GET')
      return json({ items: [], total: 0, page: 1, page_size: 8 })
    return json({ detail: `unmocked ${request.method()} ${path}` }, 404)
  })

  await page.goto('/')
  await page.getByRole('button', { name: /拉取并分析/ }).click()
  await expect(page.getByRole('heading', { name: 'fixture/methods' })).toBeVisible()
  await page.getByText('/api/items', { exact: true }).click()
  await expect(page.getByText('节点关联关系')).toBeVisible()
}

test('filters known request methods and preserves unknown and ANY candidates', async ({
  page,
}) => {
  await openGraph(page)

  const getCall = page.getByRole('group', { name: 'calls_api · GET' })
  await expect(getCall.getByRole('button', { name: /handles_GET/ })).toBeVisible()
  await expect(getCall.getByRole('button', { name: /函数入口/ })).toBeVisible()
  await expect(getCall.getByRole('button', { name: /handles_POST/ })).toHaveCount(0)

  const postCall = page.getByRole('group', { name: 'calls_api · POST' })
  await expect(
    postCall.getByRole('button', { name: /POST 处理函数 · 待运行时确认/ }),
  ).toBeVisible()
  await expect(postCall.getByRole('button', { name: /函数入口/ })).toBeVisible()
  await expect(postCall.getByRole('button', { name: /handles_GET/ })).toHaveCount(0)

  const unknownCall = page.getByRole('group', {
    name: 'calls_api',
    exact: true,
  })
  await expect(unknownCall.getByRole('button', { name: /handles_GET/ })).toBeVisible()
  await expect(
    unknownCall.getByRole('button', { name: /POST 处理函数 · 待运行时确认/ }),
  ).toBeVisible()
  await expect(unknownCall.getByRole('button', { name: /函数入口/ })).toBeVisible()
})
