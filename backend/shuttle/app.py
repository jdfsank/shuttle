"""Loopback HTTP API and static React client."""

import asyncio
import fcntl
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import agent, analysis, repository
from .models import (
    GoalApproval,
    ImportRepo,
    PlanApproval,
    Revision,
    TaskRequest,
    check_coverage,
)
from .store import Conflict, Store
from .workflow import Workflow
from .workspace import source_file, validate_baseline_files


def data_home():
    return Path(
        os.environ.get(
            "SHUTTLE_HOME", Path.home() / "Library/Application Support/Shuttle"
        )
    ).expanduser()


def create_app(home: Path | None = None, *, web_dist: Path | None = None):
    @asynccontextmanager
    async def lifespan(app):
        store = Store(home or data_home())
        with (store.home / "runtime.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as err:
                raise RuntimeError("已有一个 Shuttle 实例正在使用此数据目录") from err
            store.recover()
            app.state.store = store
            app.state.workflow = Workflow(store)
            yield
            await app.state.workflow.stop()

    app = FastAPI(title="Shuttle", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"]
    )

    @app.middleware("http")
    async def local_origin(req: Request, next_handler):
        origin = req.headers.get("origin")
        if origin and req.method not in {"GET", "HEAD", "OPTIONS"}:
            parsed = urlsplit(origin)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
                "localhost",
                "127.0.0.1",
                "::1",
            }:
                return JSONResponse(
                    {"detail": "只允许本机工作台提交操作"}, status_code=403
                )
        return await next_handler(req)

    @app.exception_handler(KeyError)
    async def missing(_req, exc):
        return JSONResponse({"detail": str(exc.args[0])}, status_code=404)

    @app.exception_handler(Conflict)
    async def stale(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(repository.RepositoryError)
    async def git_failure(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/health")
    async def health():
        sdk, github = await asyncio.gather(
            asyncio.to_thread(agent.diagnostics),
            asyncio.to_thread(repository.github_diagnostics),
        )
        return {**sdk, "github": github}

    @app.get("/api/repos")
    def repos():
        return app.state.store.repos()

    @app.post("/api/repos", status_code=201)
    async def add_repo(payload: ImportRepo):
        return await app.state.workflow.import_remote(payload.url, payload.branch)

    def repo_root(key):
        app.state.store.repo(key)
        return app.state.store.home / "repos" / key

    @app.get("/api/repos/{repo_id}/graph")
    def graph(repo_id: str):
        return analysis.graph(repo_root(repo_id))

    @app.get("/api/repos/{repo_id}/source")
    def source(repo_id: str, path: str, line: int = Query(1, ge=1)):
        file = source_file(repo_root(repo_id), path)
        if not file.is_file():
            raise HTTPException(404, "源码不存在")
        if file.stat().st_size > 2_000_000:
            raise HTTPException(413, "源码文件超过预览上限")
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except UnicodeError:
            raise HTTPException(415, "此文件不是 UTF-8 文本")
        start = max(0, min(line - 1, len(lines) - 1) - 12)
        return {
            "path": path,
            "content": "\n".join(lines[start : start + 70]),
            "start_line": start + 1,
        }

    @app.get("/api/tasks")
    def tasks(
        status: str | None = None,
        page: int = Query(1, ge=1),
        page_size: int = Query(25, ge=1, le=100),
    ):
        return app.state.store.tasks(status, page, page_size)

    @app.post("/api/tasks", status_code=202)
    async def new_task(payload: TaskRequest):
        store = app.state.store
        repo = store.repo(payload.repo_id)
        if payload.node_id:
            graph = await asyncio.to_thread(analysis.graph, repo_root(repo["id"]))
            if not any(n["id"] == payload.node_id for n in graph["nodes"]):
                raise ValueError("所选架构节点不存在")
        item = store.new_task(repo, payload.request, payload.node_id)
        app.state.workflow.schedule(item)
        return item

    @app.get("/api/tasks/{key}")
    def task(key: str):
        return {
            **app.state.store.task(key),
            "approvals": app.state.store.approvals(key),
        }

    @app.post("/api/tasks/{key}/goal", status_code=202)
    async def confirm_goal(key: str, payload: GoalApproval):
        if any(not item.answer.strip() for item in payload.goal.clarifications):
            raise ValueError("请回答目标中的待确认问题。")
        item = app.state.store.update(
            key,
            expected=payload.version,
            states={"awaiting_goal"},
            goal=payload.goal.model_dump(),
            status="aligning_plan",
            approval="goal",
            message="目标已确认",
        )
        app.state.workflow.schedule(item)
        return item

    @app.post("/api/tasks/{key}/plan", status_code=202)
    async def confirm_plan(key: str, payload: PlanApproval):
        store = app.state.store
        item = store.task(key)
        if item["version"] != payload.version or item["status"] != "awaiting_plan":
            raise Conflict("执行方案已更新，请刷新。")
        check_coverage(payload.plan, item["goal"])
        for c in payload.plan.checks:
            if c.profile not in {"node", "python", "playwright", "fullstack"}:
                raise ValueError("未知验证配置：" + c.profile)
        await asyncio.to_thread(
            validate_baseline_files,
            app.state.workflow.source(item),
            item["base"],
            [check.model_dump(exclude_none=True) for check in payload.plan.checks],
        )
        revised = item.get("revising_from")
        verify_only = bool(
            revised
            and item["candidate"]
            and revised["scope"] == payload.plan.scope
            and revised["constraints"] == payload.plan.constraints
        )
        item = store.update(
            key,
            expected=payload.version,
            states={"awaiting_plan"},
            revising_from=None,
            plan=payload.plan.model_dump(exclude_none=True),
            status="running",
            error="",
            approval="plan",
            message="执行方案已确认",
        )
        app.state.workflow.schedule(item, stage="verify" if verify_only else "running")
        return item

    @app.post("/api/tasks/{key}/revise-plan")
    async def revise_plan(key: str, payload: Revision):
        store = app.state.store
        current = store.task(key)
        if not current.get("plan"):
            raise Conflict("此任务尚无可修改的执行方案")
        return store.update(
            key,
            expected=payload.version,
            states={"blocked", "ready"},
            status="awaiting_plan",
            revising_from=current["plan"],
            error="",
            message="等待确认修订的执行方案",
        )

    @app.post("/api/tasks/{key}/retry", status_code=202)
    async def retry(key: str, payload: Revision):
        store = app.state.store
        stage = store.task(key).get("retry_stage") or "aligning_plan"
        status = "running" if stage in {"verify", "refresh"} else stage
        item = store.update(
            key,
            expected=payload.version,
            states={"blocked"},
            status=status,
            error="",
            message="从上一个确认点重试",
        )
        app.state.workflow.schedule(item, stage=stage)
        return item

    @app.post("/api/tasks/{key}/publish", status_code=202)
    async def publish(key: str, payload: Revision):
        item = app.state.store.update(
            key,
            expected=payload.version,
            states={"ready"},
            status="publishing",
            message="用户已确认发布",
        )
        app.state.workflow.schedule(item)
        return item

    @app.get("/api/tasks/{key}/events")
    async def events(key: str, req: Request, after: int = Query(0, ge=0)):
        store = app.state.store
        store.task(key)
        initial = req.headers.get("last-event-id", str(after))
        if not initial.isdecimal():
            raise ValueError("无效事件编号")

        async def stream():
            cursor = int(initial)
            while not await req.is_disconnected():
                rows = store.events(key, cursor)
                for cursor, body in rows:
                    yield f"id: {cursor}\nevent: update\ndata: {body}\n\n"
                if not rows:
                    yield ": keep-alive\n\n"
                    await asyncio.sleep(1.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/tasks/{key}/artifacts/{round_id}/{index}/{filename}")
    def artifact(key: str, round_id: int, index: int, filename: str):
        item = app.state.store.task(key)
        if round_id < 1 or index < 1 or round_id > len(item["history"]):
            raise HTTPException(404)
        checks = item["history"][round_id - 1]["checks"]
        if index > len(checks) or filename not in {
            a["name"] for a in checks[index - 1].get("artifacts", [])
        }:
            raise HTTPException(404)
        directory = (
            app.state.store.home / "artifacts" / key / str(round_id) / str(index)
        )
        path = source_file(directory, filename)
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})

    dist = web_dist or Path(__file__).resolve().parents[2] / "web/dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="workbench")
    else:

        @app.get("/")
        def setup():
            return {
                "service": "Shuttle",
                "frontend": "在 web 目录运行 npm ci 和 npm run build，然后重启服务。",
            }

    return app
