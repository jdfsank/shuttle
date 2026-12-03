const { chromium, expect } = require(
  process.cwd() + "/web/node_modules/@playwright/test",
);
(async () => {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 1000 },
    });
    const host = "http://127.0.0.1:" + process.env.ROLE_PORT;
    await page.goto(host + "/?repo=orders");
    await page
      .locator('.react-flow__node[data-id="route:/api/v2/users/"]')
      .click();
    const relation = page.getByRole("group", {
      name: "defines_get",
      exact: true,
    });
    await relation.getByText("定位关系证据").click();
    await expect(page.locator(".highlight-line")).toContainText(
      "router.register",
    );
    console.log(
      "OPENED ROUTE DECLARATION",
      await page.locator(".source-title small").innerText(),
      await page.locator(".highlight-line").innerText(),
    );
    await page
      .locator('.react-flow__node[data-id="route:/api/v2/users/"]')
      .click();
    await page
      .getByRole("group", { name: "handles_GET", exact: true })
      .getByText("定位关系证据")
      .click();
    await page.getByRole("button", { name: "打开关系终点" }).click();
    await expect(page.locator(".highlight-line")).toContainText("def list");
    console.log(
      "OPENED HANDLER",
      await page.locator(".source-title small").innerText(),
    );
    await page
      .locator('.react-flow__node[data-id="route:/api/v2/users/"]')
      .click();
    await page
      .getByRole("group", { name: "handles_HEAD", exact: true })
      .getByText("定位关系证据")
      .click();
    await expect(page.locator(".highlight-line")).toContainText("def list");
    console.log(
      "OPENED HEAD HANDLER",
      await page.locator(".source-title small").innerText(),
    );
    await page.getByRole("button", { name: "打开关系终点" }).click();
    await expect(page.locator(".highlight-line")).toContainText("def list");
    await page.getByRole("button", { name: "基于此文件提需求" }).click();
    await page
      .locator("#task-request")
      .fill("本地角色走查：给用户列表补充说明");
    const creating = page.waitForResponse(
      (r) => r.url().endsWith("/api/tasks") && r.request().method() === "POST",
    );
    await page.getByRole("button", { name: "开始目标对齐" }).click();
    const response = await creating;
    const data = await response.json();
    const save = await (
      await page.request.get(host + "/api/tasks/" + data.id)
    ).json();
    console.log("CREATED TASK", response.status(), data.node_id, save.node_id);
    await expect(
      page.getByRole("dialog").locator(".task-node-reference code"),
    ).toHaveText(save.node_id);
    console.log(
      "VISIBLE SAVED NODE",
      await page.locator(".task-node-reference code").innerText(),
    );
    if (
      response.status() !== 202 ||
      save.node_id !== "handler:backend/django_app/views.py:UserViewSet.list"
    )
      throw Error("wrong node stored");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
