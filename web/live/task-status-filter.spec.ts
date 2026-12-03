import { expect, test } from '@playwright/test'

test('filters real task records and retains the selected status after reload', async ({
  page,
}) => {
  const taskListResponses: string[] = []
  page.on('response', (response) => {
    const url = new URL(response.url())
    if (
      url.pathname === '/api/tasks' &&
      response.request().method() === 'GET'
    ) {
      taskListResponses.push(url.search)
    }
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: '最近任务' })).toBeVisible()
  await expect(page.locator('.task-row')).toHaveCount(3)

  const filterResponse = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      url.pathname === '/api/tasks' &&
      response.request().method() === 'GET' &&
      url.searchParams.get('status') === 'awaiting_goal'
    )
  })
  await page
    .getByRole('combobox', { name: '按任务状态筛选' })
    .selectOption('awaiting_goal')
  const response = await filterResponse
  expect(response.status()).toBe(200)
  await expect(page).toHaveURL(/status=awaiting_goal/)
  await expect(
    page.getByRole('combobox', { name: '按任务状态筛选' }),
  ).toHaveValue('awaiting_goal')
  await expect(page.locator('.task-row')).toHaveCount(1)
  await expect(page.locator('.task-row')).toContainText('E2E 目标确认任务')
  await expect(page.locator('.task-row')).not.toContainText('E2E 方案确认任务')
  await expect(page.locator('.task-row')).not.toContainText('E2E 等待发布任务')
  await expect(page.locator('.task-total')).toHaveText('1')

  const body = (await response.json()) as {
    total: number
    items: Array<{ status: string; request: string }>
  }
  expect(body.total).toBe(1)
  expect(body.items).toEqual([
    expect.objectContaining({
      status: 'awaiting_goal',
      request: 'E2E 目标确认任务',
    }),
  ])

  await page.reload()
  await expect(
    page.getByRole('combobox', { name: '按任务状态筛选' }),
  ).toHaveValue('awaiting_goal')
  await expect(page.locator('.task-row')).toHaveCount(1)
  await expect(page.locator('.task-row')).toContainText('E2E 目标确认任务')
  expect(
    taskListResponses.some((query) => query.includes('status=awaiting_goal')),
  ).toBe(true)
})
