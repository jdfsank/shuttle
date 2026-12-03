import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from uuid import uuid4

from . import agent, analysis, repository, runner
from .models import Goal, Plan, check_coverage
from .workspace import (
    baseline_review_rules,
    checkout,
    diff_text,
    gate_paths,
    git,
    record_candidate,
    restore_gates,
)


def draft_body(task):
    current = task["history"][-1]
    lines = ["## 改动", task["goal"]["goal"], "", current["summary"], "", "## 验收条件"]
    lines.extend(
        f"{i}. {answer}" for i, answer in enumerate(task["goal"]["acceptance"], 1)
    )
    clarifications = [
        item
        for item in task["goal"].get("clarifications", [])
        if item.get("question") and item.get("answer", "").strip()
    ]
    if clarifications:
        lines.extend(["", "## 已确认的补充说明"])
        lines.extend(
            f"- {item['question']}：{item['answer']}" for item in clarifications
        )
    lines.extend(
        [
            "",
            "## 运行证据",
            f"基线 `{task['base']}`，候选提交 `{task['candidate']}`",
            "",
        ]
    )
    for check in current["checks"]:
        axes = [
            str(value)
            for key, value in (check.get("environment") or {}).items()
            if key != "flags" and value
        ]
        environment = " / ".join([check["profile"], *axes])
        indices = "、".join(str(index) for index in check["acceptance"])
        details = [environment, check["strategy"], check["status"], f"验收 {indices}"]
        if check.get("exit_code") is not None:
            details.append(f"退出码 {check['exit_code']}")
        lines.append(f"- **{check['name']}** · " + " · ".join(details))
        verification = check.get("verification")
        if isinstance(verification, dict):
            candidate = verification.get("candidate") or {}
            baseline = verification.get("baseline")
            if isinstance(candidate, dict):
                lines.append(
                    "  - 候选检查："
                    + str(candidate.get("status", "unknown"))
                    + _exit_code_text(candidate.get("exit_code"))
                )
            if isinstance(baseline, dict):
                lines.append(
                    "  - 基线复核："
                    + str(baseline.get("status", "unknown"))
                    + _exit_code_text(baseline.get("exit_code"))
                )
            restored = verification.get("restored_files")
            if isinstance(restored, list) and restored:
                lines.append("  - 基线复核恢复文件：" + ", ".join(restored))
    lines.extend(
        [
            "",
            "## 审查与范围",
            f"共记录 {len(task['history'])} 轮，最终候选已完成独立审查。",
        ]
    )
    for finding in current["review"]["findings"]:
        lines.append(
            f"- {finding['severity']} · `{finding['path']}:{finding['line']}` · {finding['message']}"
        )
    for exclusion in task["goal"].get("non_goals", []):
        lines.append("- 范围外：" + exclusion)
    lines.extend(
        [
            "本次运行的详细日志和浏览器产物保存在发起任务的 Shuttle 工作台。",
            "",
            "## 回退",
            "可通过撤回该 PR 的合并提交回退本次改动。",
        ]
    )
    return "\n".join(lines)[:60_000]


def _exit_code_text(value):
    return f"，退出码 {value}" if value is not None else "，退出码未知"


def _verification_result(candidate, baseline, restored_files):
    stages = [candidate, *([baseline] if baseline is not None else [])]
    statuses = [stage.get("status") for stage in stages]
    if "blocked" in statuses:
        status = "blocked"
    elif all(value == "passed" for value in statuses):
        status = "passed"
    else:
        status = "failed"

    exit_code = candidate.get("exit_code")
    if exit_code in (None, 0) and baseline is not None:
        exit_code = baseline.get("exit_code")

    logs = ["候选检查\n" + str(candidate.get("log", ""))]
    if baseline is not None:
        logs.append("基线验收规则复核\n" + str(baseline.get("log", "")))
    return {
        "status": status,
        "exit_code": exit_code,
        "log": "\n\n".join(logs),
        "verification": {
            "candidate": candidate,
            "baseline": baseline,
            "restored_files": list(restored_files),
        },
    }


class Workflow:
    def __init__(self, store):
        self.store = store
        self.jobs = set()
        self.slot = asyncio.Semaphore(1)

    def schedule(self, item, stage=None):
        job = asyncio.create_task(self._drive(item["id"], stage or item["status"]))
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    async def stop(self):
        for job in tuple(self.jobs):
            job.cancel()
        if self.jobs:
            await asyncio.gather(*self.jobs, return_exceptions=True)

    async def _drive(self, key, stage):
        try:
            async with self.slot:
                item = self.store.task(key)
                if stage == "aligning_goal":
                    await self.align_goal(item)
                elif stage == "aligning_plan":
                    await self.align_plan(item)
                elif stage in ("running", "verify"):
                    await self.run(item, verify_first=stage == "verify")
                elif stage == "publishing":
                    await self.publish(item)
                elif stage == "refresh":
                    await self.refresh(item)
                else:
                    raise ValueError("未知任务阶段")
        except Exception as error:  # noqa: BLE001 - persist all worker failures at the job boundary
            # A failed result is always accompanied by its last durable checkpoint.
            current = self.store.task(key)
            retry = (
                current["status"]
                if current["status"] in {"aligning_plan", "aligning_goal"}
                else stage
            )
            if retry in ("running", "verify") and current.get("candidate"):
                retry = "verify"
            self.store.update(
                key,
                status="blocked",
                error=str(error)[:2000] or type(error).__name__,
                retry_stage=retry,
                message="任务需要处理",
            )

    async def import_remote(self, url, branch):
        key = uuid4().hex
        location = self.store.home / "repos" / key
        data = await asyncio.to_thread(repository.import_repo, url, branch, location)
        return self.store.add_repo(
            {
                "id": key,
                "url": data["url"],
                "branch": data["branch"],
                "commit": data["commit"],
                "name": data["url"].rstrip("/").rsplit("/", 1)[-1],
            }
        )

    def source(self, item):
        return self.store.home / "repos" / item["repo_id"]

    def vault(self, item):
        return self.store.home / "tasks" / item["id"]

    async def context(self, item):
        meta = self.store.repo(item["repo_id"])
        ctx = {
            "repo": meta,
            "request": item["request"],
            "base": item["base"],
            "allow_entire_repo": bool(
                item.get("plan") and "." in item["plan"]["scope"]
            ),
        }
        if item["node_id"]:
            graph = await asyncio.to_thread(analysis.graph, self.source(item))
            ctx["node"] = next(
                (n for n in graph["nodes"] if n["id"] == item["node_id"]), None
            )
        return ctx

    async def align_goal(self, item):
        proposal = await agent.propose_goal(
            self.source(item), item["request"], await self.context(item)
        )
        goal = Goal.model_validate(proposal).model_dump()
        self.store.update(
            item["id"],
            status="awaiting_goal",
            goal=goal,
            error="",
            message="请确认任务目标",
        )

    async def align_plan(self, item):
        ctx = await self.context(item)
        ctx["previous_plan"] = item.get("plan")
        ctx["prior_feedback"] = item.get("alignment_feedback", "")
        proposal = await agent.propose_plan(self.source(item), item["goal"], ctx)
        plan = Plan.model_validate(proposal)
        check_coverage(plan, item["goal"])
        self.store.update(
            item["id"],
            status="awaiting_plan",
            plan=plan.model_dump(exclude_none=True),
            error="",
            message="请确认执行范围和验证矩阵",
        )

    async def ensure_vault(self, item):
        vault = self.vault(item)
        if not vault.is_dir():
            with TemporaryDirectory(dir=vault.parent) as tmp:
                fresh = Path(tmp) / "repo"
                await asyncio.to_thread(
                    checkout, self.source(item), item["base"], fresh
                )
                fresh.rename(vault)
        return vault

    async def run(self, item, verify_first=False):
        key, base = item["id"], item["base"]
        vault = await self.ensure_vault(item)
        history = list(item["history"])
        plan, goal = item["plan"], item["goal"]
        tip = item.get("candidate") or base
        for attempt in range(3):
            with TemporaryDirectory(dir=vault.parent) as tmp:
                root = Path(tmp) / "work"
                await asyncio.to_thread(checkout, vault, tip, root)
                summary = "重新验证候选版本"
                if not (verify_first and attempt == 0):
                    result = await agent.implement(
                        root, goal, plan, history, await self.context(item)
                    )
                    summary = result["summary"]
                    if result.get("needs_replan"):
                        self.store.update(
                            key,
                            status="aligning_plan",
                            alignment_feedback=summary,
                            error="",
                            message="执行范围需要重新对齐",
                        )
                        await self.align_plan(self.store.task(key))
                        return
                    tip = await asyncio.to_thread(
                        record_candidate, root, vault, base, plan["scope"]
                    )
                delta = await asyncio.to_thread(diff_text, vault, base, tip)
                if len(delta.encode()) > 750_000:
                    raise ValueError("本次差异超过审查上限，请缩小任务范围。")
                self.store.update(
                    key,
                    candidate=tip,
                    diff=delta,
                    message="候选版本已保存",
                )
                current = {
                    "round": len(history) + 1,
                    "candidate": tip,
                    "summary": summary,
                    "review": {"status": "not_run", "findings": []},
                    "checks": [],
                }
                history.append(current)
                pending = [dict(**c, status="not_run", log="") for c in plan["checks"]]
                current["checks"] = pending
                self.store.update(key, history=history, message="开始运行验证矩阵")
                protected = await asyncio.to_thread(
                    gate_paths, vault, base, tip, plan["checks"]
                )
                protected_root = Path(tmp) / "baseline-rules"
                if protected:
                    await asyncio.to_thread(checkout, vault, tip, protected_root)
                    await asyncio.to_thread(
                        restore_gates, protected_root, base, protected
                    )
                for i, check in enumerate(plan["checks"]):
                    artifact_dir = (
                        self.store.home
                        / "artifacts"
                        / key
                        / str(current["round"])
                        / str(i + 1)
                    )
                    artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    candidate_result = await runner.verify(
                        root, {**check, "_artifacts_dir": str(artifact_dir)}
                    )
                    candidate_result["artifacts"] = [
                        {
                            "name": name,
                            "url": f"/api/tasks/{key}/artifacts/{current['round']}/{i + 1}/{quote(name, safe='')}",
                        }
                        for name in candidate_result.get("artifacts", [])
                        if isinstance(name, str) and Path(name).name == name
                    ]
                    baseline_result = None
                    if candidate_result.get("status") == "passed" and protected:
                        baseline_result = await runner.verify(protected_root, check)
                    result = {
                        **candidate_result,
                        **_verification_result(
                            candidate_result, baseline_result, protected
                        ),
                    }
                    pending[i] = {**check, **result, "candidate": tip}
                    self.store.update(
                        key, history=history, message="验证结束 · " + check["name"]
                    )
                statuses = [r["status"] for r in pending]
                if "blocked" in statuses:
                    self.store.update(
                        key,
                        status="blocked",
                        error="验证环境受阻，请查看日志并重试。",
                        retry_stage="verify",
                        message="验证环境受阻",
                    )
                    return
                self.store.update(key, history=history, message="正在独立审查候选差异")
                rules = await asyncio.to_thread(baseline_review_rules, vault, base, tip)
                verdict = await agent.review(
                    root, goal, {**plan, "baseline_review_rules": rules}, delta, history
                )
                findings = verdict["findings"]
                if not isinstance(findings, list) or any(
                    not isinstance(x, dict) for x in findings
                ):
                    raise ValueError("审查结果格式无效")
                current["review"] = {**verdict, "status": "completed"}
                self.store.update(key, history=history, message="审查结束")
                important = [
                    f
                    for f in findings
                    if str(f.get("severity", "")).lower()
                    not in {
                        "nit",
                        "low",
                        "info",
                        "pre-existing",
                        "preexisting",
                        "pre_existing",
                    }
                ]
                if all(s == "passed" for s in statuses) and not important:
                    refreshed = self.store.task(key)
                    pending_base = refreshed.get("publish_reconfirmation_pending_base")
                    publication = (
                        {
                            "reason": "base_advanced",
                            "previous_base": pending_base,
                            "base": base,
                            "validated_round": current["round"],
                        }
                        if pending_base
                        else None
                    )
                    self.store.update(
                        key,
                        status="ready",
                        error="",
                        retry_stage=None,
                        message="已完成，等待查看结果并发布",
                        **(
                            {
                                "publish_reconfirmation": publication,
                                "publish_reconfirmation_pending_base": None,
                            }
                            if publication
                            else {}
                        ),
                    )
                    return
        self.store.update(
            key,
            status="blocked",
            retry_stage="aligning_plan",
            alignment_feedback="三轮复核仍有未解决的问题，请调整执行方案。",
            error="三轮后仍有检查或审查发现未通过，请重新对齐方案。",
            message="审查达到轮次上限",
        )

    async def publish(self, item):
        repo = self.store.repo(item["repo_id"])
        try:
            pr = await asyncio.to_thread(
                repository.publish,
                self.vault(item),
                repo["url"],
                repo["branch"],
                item["base"],
                item["id"],
                item["goal"]["goal"][:160],
                draft_body(item),
                item["candidate"],
            )
        except repository.StaleBase:
            self.store.update(
                item["id"],
                status="running",
                retry_stage="refresh",
                error="",
                message="目标分支已更新，正在重建候选版本",
                publish_reconfirmation_pending_base=item["base"],
            )
            try:
                await self.refresh(item)
            except Exception as exc:  # noqa: BLE001 - retain the refresh checkpoint
                self.store.update(
                    item["id"],
                    status="blocked",
                    retry_stage="refresh",
                    error=str(exc)[:2000],
                    message="更新基线失败",
                )
            return
        self.store.update(
            item["id"],
            status="published",
            pr_url=pr["url"],
            error="",
            message="草稿 PR 已创建",
        )

    async def refresh(self, item):
        old = self.store.repo(item["repo_id"])
        new = await self.import_remote(old["url"], old["branch"])
        source = self.store.home / "repos" / new["id"]
        vault = self.vault(item)
        patch = await asyncio.to_thread(
            git, vault, "diff", "--binary", item["base"], item["candidate"], binary=True
        )
        with TemporaryDirectory(dir=vault.parent) as tmp:
            root = Path(tmp) / "work"
            await asyncio.to_thread(checkout, source, new["commit"], root)
            await asyncio.to_thread(
                git, vault, "fetch", "--quiet", "--", str(source), new["commit"]
            )
            try:
                await asyncio.to_thread(
                    git, root, "apply", "--3way", "--index", "-", data=patch
                )
                candidate = await asyncio.to_thread(
                    record_candidate, root, vault, new["commit"], item["plan"]["scope"]
                )
            except ValueError:
                updated = self.store.update(
                    item["id"],
                    repo_id=new["id"],
                    base=new["commit"],
                    candidate=None,
                    diff="",
                    status="aligning_plan",
                    node_id=None,
                    alignment_feedback="目标分支前移且存在冲突，需基于新代码重新规划。",
                    message="请重新对齐新基线上的执行方案",
                )
                await self.align_plan(updated)
                return
        updated = self.store.update(
            item["id"],
            repo_id=new["id"],
            base=new["commit"],
            candidate=candidate,
            status="running",
            node_id=None,
            message="重新验证更新后的候选版本",
        )
        await self.run(updated, verify_first=True)
