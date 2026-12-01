import { expect, test, type Page, type Request } from '@playwright/test'

const filterStatus = 'needs_confirmation'
const readyTitle = 'E2E 等待发布任务'
const confirmationToggle = (page: Page) =>
  page.getByRole('button', { name: '待我确认', exact: true })
const statusSelect = (page: Page) =>
  page.getByRole('combobox', { name: '按任务状态筛选' })

const isTaskListUrl = (url: URL, status: string | null) =>
  url.pathname === '/api/tasks' &&
  url.searchParams.get('status') === status &&
  url.searchParams.get('page') === '1'

const isTaskListRequest = (request: Request, status: string | null) =>
  request.method() === 'GET' && isTaskListUrl(new URL(request.url()), status)

const waitForTaskList = (page: Page, status: string | null) =>
  page.waitForResponse((response) => isTaskListRequest(response.request(), status))

async function expectConfirmationFilter(page: Page) {
  const rows = page.locator('.task-row')
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get('status') === filterStatus &&
      url.searchParams.get('page') === '1',
  )
  await expect(confirmationToggle(page)).toHaveAttribute('aria-pressed', 'true')
  await expect(statusSelect(page).locator('option:checked')).toHaveText('选择单个状态')
  await expect(rows).toHaveCount(2)
  await expect(rows.getByText('E2E 目标确认任务', { exact: true })).toBeVisible()
  await expect(rows.getByText('E2E 方案确认任务', { exact: true })).toBeVisible()
  await expect(rows.getByText(readyTitle, { exact: true })).toHaveCount(0)
  await expect(page.locator('.task-total')).toHaveText('2')
}

test('待我确认聚合两种待确认任务，刷新后保留筛选', async ({ page }) => {
  const toggle = confirmationToggle(page)
  const rows = page.locator('.task-row')
  const ready = rows.getByText(readyTitle, { exact: true })

  await page.goto('/')
  await expect(rows).toHaveCount(3)
  await expect(ready).toBeVisible()
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')

  const [filtered] = await Promise.all([
    waitForTaskList(page, filterStatus),
    toggle.click(),
  ])
  expect(filtered.status()).toBe(200)
  await expectConfirmationFilter(page)

  const [reloaded] = await Promise.all([
    waitForTaskList(page, filterStatus),
    page.reload(),
  ])
  expect(reloaded.status()).toBe(200)
  await expectConfirmationFilter(page)

  const [cleared] = await Promise.all([waitForTaskList(page, null), toggle.click()])
  expect(cleared.status()).toBe(200)
  await expect(page).toHaveURL((url) => !url.searchParams.has('status'))
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await expect(statusSelect(page)).toHaveValue('')
  await expect(rows).toHaveCount(3)
  await expect(ready).toBeVisible()
})

test('迟到的真实未筛选响应不会覆盖待我确认结果', async ({ page }) => {
  await page.goto(`/?status=${filterStatus}&page=1`)
  await expectConfirmationFilter(page)
  const toggle = confirmationToggle(page)

  let releaseUnfiltered!: () => void
  const holdUnfiltered = new Promise<void>((resolve) => {
    releaseUnfiltered = resolve
  })
  await page.route((url) => isTaskListUrl(url, null), async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback()
      return
    }
    const response = await route.fetch()
    // 透传真正的 API 响应，只控制它送达浏览器的时机。
    await holdUnfiltered
    await route.fulfill({ response })
  })

  try {
    await Promise.all([
      page.waitForRequest((request) => isTaskListRequest(request, null)),
      toggle.click(),
    ])
    await expect(toggle).toHaveAttribute('aria-pressed', 'false')

    const [reselected] = await Promise.all([
      waitForTaskList(page, filterStatus),
      toggle.click(),
    ])
    expect(reselected.status()).toBe(200)
    await reselected.finished()
    await expect(
      page.getByRole('button', { name: '刷新任务列表' }).locator('.spin'),
    ).toHaveCount(0)
    await expectConfirmationFilter(page)

    const lateResponse = waitForTaskList(page, null)
    releaseUnfiltered()
    const unfiltered = await lateResponse
    expect(unfiltered.status()).toBe(200)
    expect(await unfiltered.json()).toMatchObject({
      total: 3,
      items: expect.arrayContaining([
        expect.objectContaining({ status: 'ready', request: readyTitle }),
      ]),
    })
    // 等浏览器有机会处理旧响应并提交视图，再检查列表未被替换。
    await page.evaluate(() => new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    }))
    await expectConfirmationFilter(page)
  } finally {
    releaseUnfiltered()
  }
})
