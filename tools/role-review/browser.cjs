const { chromium, expect } = require(
  process.cwd() + "/web/node_modules/@playwright/test",
);
const path = require("node:path");
const base = process.env.ROLE_OUTPUT;
const scenario = process.argv[2];
const host = "http://127.0.0.1:" + process.env.ROLE_PORT;
(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 1000 },
      locale: "zh-CN",
    });
    page.setDefaultTimeout(12000);
    const trace = [];
    page.on("request", (r) => {
      if (r.url().includes("/api/"))
        trace.push(r.method() + " " + new URL(r.url()).pathname);
    });
    await page.goto(host + "/", { waitUntil: "domcontentloaded" });
    if (scenario === "public") {
      const addr = page.getByRole("textbox", { name: "仓库地址" });
      const submit = page.getByRole("button", { name: "拉取并分析" });
      const repoUrl = "https://github.com/pypa/sampleproject";
      await addr.fill("git@github.com:pypa/sampleproject.git");
      await submit.click();
      const err = page.locator(".inline-error").filter({ hasText: "HTTPS" });
      await err.waitFor();
      console.log("SSH error", await err.innerText());
      await addr.fill(repoUrl);
      const mark = trace.length;
      if (process.env.ROLE_BRANCH)
        await page.getByPlaceholder("默认分支").fill(process.env.ROLE_BRANCH);
      const t = Date.now();
      const response = page.waitForResponse(
        (r) =>
          new URL(r.url()).pathname === "/api/repos" &&
          r.request().method() === "POST",
        { timeout: 95000 },
      );
      await err.getByRole("button", { name: "重试" }).click();
      const rc = await response;
      const record = await rc.json();
      console.log("Import", rc.status(), Date.now() - t, "ms", record);
      if (!rc.ok()) throw Error("Public import failed");
      await page
        .locator(".node-count")
        .filter({ hasText: /[1-9]\d* 个组件/ })
        .waitFor();
      console.log(
        "UI graph",
        await page.locator(".node-count").innerText(),
        "metadata",
        await page.locator(".repo-metadata").innerText(),
      );
      if (trace.slice(mark).filter((v) => v === "POST /api/repos").length !== 1)
        throw Error("wrong number of import requests");
      await page
        .locator("#task-request")
        .fill(
          "请在这个公开 Python 示例项目的 README 中补一条说明，让新用户知道如何验证示例函数。仅文档变更，沿用仓库已有命令。",
        );
      const create = page.waitForResponse(
        (r) =>
          new URL(r.url()).pathname === "/api/tasks" &&
          r.request().method() === "POST",
      );
      const t2 = Date.now();
      await page.getByRole("button", { name: "开始目标对齐" }).click();
      const task = await (await create).json();
      console.log("Created", task.id, task.status);
      await page
        .locator("#goal-draft, .task-error")
        .first()
        .waitFor({ timeout: 195000 });
      const json = await (
        await page.request.get(host + "/api/tasks/" + task.id)
      ).json();
      console.log(
        "Goal result",
        Date.now() - t2,
        "ms",
        json.status,
        json.goal?.goal,
        json.goal?.acceptance,
        json.error,
      );
      if (json.status !== "awaiting_goal" || !json.goal?.acceptance?.length)
        throw Error("No goal proposed");
      await page.screenshot({ path: path.join(base, "onboard.png") });
    } else if (scenario === "pm") {
      await page
        .locator(".task-row")
        .filter({ hasText: "让客服按日期导出已付款订单" })
        .click();
      const drawer = page.getByRole("dialog");
      await page.locator("#goal-draft").waitFor();
      console.log("Draft state", await drawer.locator("h2").innerText());
      if (await drawer.getByText("已确认的目标", { exact: true }).isVisible())
        throw Error("draft labeled approved");
      await drawer.getByRole("button", { name: "确认目标" }).click();
      console.log(
        "Unanswered",
        await drawer.locator(".drawer-error").innerText(),
      );
      const answer =
        process.env.ROLE_DECISION || "Asia/Shanghai（UTC+8），边界取本地零点。";
      await page.locator("#clarification-0").fill(answer);
      await page
        .locator("#acceptance-draft")
        .fill("导出范围仅含已付款订单。\n结束日次日零点的订单排除。");
      await page.locator("#non-goals-draft").fill("本次不导出退款记录。");
      const mark = trace.length;
      await drawer.getByRole("button", { name: "确认目标" }).click();
      await drawer.getByText("确认方案并执行", { exact: true }).waitFor();
      await drawer.getByRole("button", { name: "关闭任务详情" }).click();
      await page.reload();
      await page
        .locator(".task-row")
        .filter({ hasText: "让客服按日期导出已付款订单" })
        .click();
      await drawer.getByText("确认方案并执行", { exact: true }).waitFor();
      console.log(
        "Confirm POST",
        trace.slice(mark).filter((s) => s.startsWith("POST")),
      );
      console.log(
        "Reopened confirmed section",
        await drawer.locator(".confirmed-block").innerText(),
      );
      console.log(
        "Visible answer?",
        (await drawer.innerText()).includes(answer),
      );
      if (!(await drawer.innerText()).includes(answer))
        throw Error("decision missing");
      const taskId = new URL(page.url()).searchParams.get("task");
      const json = await (
        await page.request.get(host + "/api/tasks/" + taskId)
      ).json();
      console.log(
        "API status, saved approval",
        json.status,
        json.approvals.map((a) => [a.kind, a.document.clarifications]),
      );
      console.log("API answer", json.goal.clarifications);
      if (
        json.approvals.filter(
          (a) =>
            a.kind === "goal" && a.document.clarifications[0].answer === answer,
        ).length !== 1
      )
        throw Error("wrong stored approval");
      await page.screenshot({ path: path.join(base, "pm.png") });
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
