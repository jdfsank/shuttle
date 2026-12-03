import { expect, test } from '@playwright/test'

test('shows each verification stage and keeps archived logs readable', async ({ page }) => {
  const check = { name: '边界验收', profile: 'python', strategy: 'unit', command: 'pytest', acceptance: [1] }
  const structured = {
    ...check, status: 'failed', exit_code: 2, log: '兼容摘要',
    verification: {
      candidate: { status: 'passed', exit_code: 0, log: '候选命令通过' },
      baseline: { status: 'failed', exit_code: 2, log: '原验收失败' },
      restored_files: ['tests/test_boundary.py'],
    },
  }
  const legacy = { ...check, status: 'passed', log: '旧版完整日志' }
  const task = {
    id: 'history', repo_id: 'sample', version: 9, status: 'blocked', request: '复核边界',
    history: [legacy, structured].map((item, i) => ({
      round: i + 1, candidate: 'sample', summary: '', review: { findings: [] }, checks: [item],
    })),
  }
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/tasks/history') return route.fulfill({ json: task })
    if (path === '/api/repos') return route.fulfill({ json: [] })
    if (path === '/api/tasks') return route.fulfill({ json: { items: [task], total: 1, page: 1, page_size: 8 } })
    const ready = { ok: true, message: '' }
    return route.fulfill({ json: { sdk: ready, docker: ready, github: ready } })
  })
  await page.goto('/?task=history')
  const rows = page.locator('details.check-row')
  await rows.nth(1).locator('summary').click()
  await expect(rows.nth(1)).toContainText('总退出码 2')
  const phases = rows.nth(1).locator('.check-stage')
  await expect(phases.first()).toContainText('通过 · 退出码 0')
  await expect(phases.last()).toContainText('失败 · 退出码 2')
  await expect(phases.last()).toContainText('tests/test_boundary.py')
  await expect(phases.last().locator('pre')).toHaveText('原验收失败')
  await rows.first().locator('summary').click()
  await expect(rows.first().locator('pre')).toHaveText('旧版完整日志')
})
