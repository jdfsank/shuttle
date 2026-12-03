import { expect, test } from '@playwright/test'

test('disambiguates overlapping endpoint templates by pattern and handler', async ({ page }) => {
  const repo = { id: 'users', name: 'users', branch: 'main', url: 'https://github.com/example/users', commit: '12345678' }
  const endpoint = { id: 'route:/api/lookup/{}/', label: '/api/lookup/{}/', kind: 'endpoint', path: '', line: 0 }
  const routes = [
    { name: 'find_by_id', pattern: '/api/lookup/(?P<user_id>[0-9]+)/', line: 3 },
    { name: 'find_by_slug', pattern: '/api/lookup/(?P<slug>[a-z]+)/', line: 6 },
  ]
  const nodes = [endpoint, ...routes.map(r => ({
    id: r.name, label: r.name, kind: 'handler', path: 'views.py', line: r.line,
  }))]
  const edges = routes.map(r => ({
    source: endpoint.id, target: r.name, path: 'views.py', line: r.line,
    kind: 'handles_GET', confidence: 'high', pattern: r.pattern,
  }))
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/repos') return route.fulfill({ json: [repo] })
    if (url.pathname.endsWith('/graph')) return route.fulfill({ json: { nodes, edges } })
    if (url.pathname.endsWith('/source')) return route.fulfill({
      json: { path: 'views.py', content: '\n\ndef find_by_id():\n    pass\n\ndef find_by_slug():\n    pass', start_line: 1 },
    })
    if (url.pathname === '/api/tasks')
      return route.fulfill({ json: { items: [], page: 1, total: 0, page_size: 8 } })
    const ready = { ok: true, message: '就绪' }
    return route.fulfill({ json: { sdk: ready, github: ready, docker: ready } })
  })
  await page.goto('/?repo=users')
  for (const item of routes) {
    await page.locator('.react-flow__node[data-id="route:/api/lookup/{}/"]').click()
    const row = page.getByRole('group', { name: 'handles_GET', exact: true }).filter({ hasText: item.pattern })
    await expect(row).toContainText(item.name)
    await row.getByRole('button', { name: '定位关系证据' }).click()
    await expect(page.locator('.highlight-line')).toContainText(`def ${item.name}()`)
  }
})
