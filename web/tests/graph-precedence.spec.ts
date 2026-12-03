import { expect, test } from '@playwright/test'

const repo = {
  id: 'precedence-fixture',
  url: 'https://github.com/fixture/precedence',
  branch: 'main',
  commit: 'abc123456789',
  name: 'fixture/precedence',
}

const endpointId = 'route:/api/items/{}'

const graph = {
  nodes: [
    {
      id: 'frontend/client.ts',
      label: 'client.ts',
      kind: 'module',
      path: 'frontend/client.ts',
      line: 4,
    },
    {
      id: 'backend/urls.py',
      label: 'urls.py',
      kind: 'module',
      path: 'backend/urls.py',
      line: 1,
    },
    {
      id: 'backend/shadow_urls.py',
      label: 'shadow_urls.py',
      kind: 'module',
      path: 'backend/shadow_urls.py',
      line: 1,
    },
    {
      id: endpointId,
      label: '/api/items/{}',
      kind: 'endpoint',
      path: '',
      line: 0,
    },
    {
      id: 'handler:backend/first_views.py:first_item',
      label: 'first_item',
      kind: 'handler',
      path: 'backend/first_views.py',
      line: 10,
    },
    {
      id: 'handler:backend/shadow_views.py:shadowed_post',
      label: 'shadowed_post',
      kind: 'handler',
      path: 'backend/shadow_views.py',
      line: 22,
    },
  ],
  edges: [
    {
      source: 'frontend/client.ts',
      target: endpointId,
      kind: 'calls_api',
      confidence: 'high',
      path: 'frontend/client.ts',
      line: 4,
      pattern: '/api/items/42/',
      request_method: 'POST',
    },
    {
      source: 'backend/urls.py',
      target: endpointId,
      kind: 'defines_post',
      confidence: 'high',
      path: 'backend/urls.py',
      line: 8,
      pattern: '/api/items/(?P<item_id>[0-9]+)/',
      django_group: 'backend/urls.py:urlpatterns',
      django_order: 1,
      reachable: true,
    },
    {
      source: endpointId,
      target: 'handler:backend/first_views.py:first_item',
      kind: 'handles_POST',
      confidence: 'high',
      path: 'backend/first_views.py',
      line: 10,
      pattern: '/api/items/(?P<item_id>[0-9]+)/',
      django_group: 'backend/urls.py:urlpatterns',
      django_order: 1,
      reachable: true,
    },
    {
      source: 'backend/shadow_urls.py',
      target: endpointId,
      kind: 'shadowed_route',
      confidence: 'high',
      path: 'backend/shadow_urls.py',
      line: 12,
      pattern: '/api/items/(?P<item_id>[0-9]+)/',
      django_group: 'backend/urls.py:urlpatterns',
      django_order: 2,
      reachable: false,
      shadowed_by: { path: 'backend/urls.py', line: 8 },
    },
    {
      source: endpointId,
      target: 'handler:backend/shadow_views.py:shadowed_post',
      kind: 'shadowed_handles_POST',
      confidence: 'high',
      path: 'backend/shadow_views.py',
      line: 22,
      pattern: '/api/items/(?P<item_id>[0-9]+)/',
      django_group: 'backend/urls.py:urlpatterns',
      django_order: 2,
      reachable: false,
      shadowed_by: { path: 'backend/urls.py', line: 8 },
    },
  ],
}

test('shows shadowed Django declaration and excludes its handler from POST candidates', async ({
  page,
}) => {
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
        sdk: { ok: true, message: 'ready' },
        docker: { ok: true, message: 'ready' },
        github: { ok: true, message: 'ready' },
      })
    if (pathname === '/repos') return json([repo])
    if (pathname === `/repos/${repo.id}/graph`) return json(graph)
    if (pathname === `/repos/${repo.id}/source`) {
      const sourcePath = url.searchParams.get('path') ?? ''
      const line = Number(url.searchParams.get('line') ?? 1)
      const lines = Array.from({ length: Math.max(line, 22) }, (_, index) =>
        `line ${index + 1}`,
      )
      if (sourcePath === 'backend/shadow_urls.py' && line === 12)
        lines[11] = "path('api/items/<int:item_id>/', shadowed_post)"
      if (sourcePath === 'backend/urls.py' && line === 8)
        lines[7] = "path('api/items/<int:item_id>/', first_item)"
      if (sourcePath === 'backend/shadow_views.py' && line === 22)
        lines[21] = 'def shadowed_post(request, item_id):'
      if (sourcePath === 'backend/first_views.py' && line === 10)
        lines[9] = 'def first_item(request, item_id):'
      if (sourcePath === 'frontend/client.ts')
        lines[3] = "api('/items/42/', { method: 'POST' })"
      return json({ path: sourcePath, start_line: 1, content: lines.join('\n') })
    }
    if (pathname === '/tasks' && request.method === 'GET')
      return json({ items: [], total: 0, page: 1, page_size: 8 })
    return json({ detail: `unmocked ${request.method()} ${pathname}` }, 404)
  })

  await page.goto(`/?repo=${repo.id}`)
  await expect(page.getByRole('heading', { name: repo.name })).toBeVisible()
  await page.locator(`.react-flow__node[data-id="${endpointId}"]`).click()
  await expect(page.getByText('节点关联关系')).toBeVisible()
  const shadowedDeclaration = page
    .locator('.graph-related-edge')
    .filter({ hasText: '已遮蔽的路由声明' })
  await expect(shadowedDeclaration).toBeVisible()
  await expect(shadowedDeclaration).toContainText('backend/urls.py:8')

  await shadowedDeclaration
    .getByRole('button', { name: '查看先匹配的声明' })
    .click()
  await expect(page.locator('.source-title small')).toHaveText('backend/urls.py:8')
  await expect(page.locator('.source-code .highlight-line')).toContainText(
    "path('api/items/<int:item_id>/', first_item)",
  )

  await page.locator('.react-flow__node[data-id="frontend/client.ts"]').click()
  const postCall = page.getByRole('group', { name: 'calls_api · POST' })
  await postCall.getByRole('button', { name: '定位关系证据' }).click()
  await expect(page.locator('.graph-edge-details')).toContainText('POST 请求')
  await expect(page.locator('.graph-edge-handlers')).toContainText('first_item')
  await expect(page.locator('.graph-edge-handlers')).not.toContainText('shadowed_post')
})
