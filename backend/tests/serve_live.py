"""Serve deterministic, seeded task data and the built frontend for live E2E."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))

from shuttle import agent, repository  # noqa: E402
from shuttle.app import create_app  # noqa: E402
from shuttle.store import Store  # noqa: E402
import uvicorn  # noqa: E402


def seed(home: Path) -> None:
    store = Store(home)
    checkout = home / "repos" / "live-repo"
    checkout.mkdir(parents=True, exist_ok=True)
    repo = {
        "id": "live-repo",
        "name": "fixture/repository",
        "url": "https://github.com/fixture/repository",
        "branch": "main",
        "commit": "1" * 40,
        "path": str(checkout),
    }
    store.add_repo(repo)

    goal_task = store.new_task(repo, "E2E 目标确认任务", None)
    store.update(goal_task["id"], status="awaiting_goal")

    plan_task = store.new_task(repo, "E2E 方案确认任务", None)
    store.update(
        plan_task["id"],
        status="awaiting_plan",
        goal={
            "goal": "准备执行任务",
            "acceptance": ["结果可复核"],
            "non_goals": [],
            "clarifications": [],
        },
        plan={
            "scope": ["."],
            "constraints": ["保留兼容行为"],
            "checks": [
                {
                    "name": "静态检查",
                    "profile": "python",
                    "strategy": "unit",
                    "command": "pytest",
                    "acceptance": [1],
                }
            ],
        },
    )

    ready_task = store.new_task(repo, "E2E 等待发布任务", None)
    store.update(
        ready_task["id"],
        status="ready",
        goal={
            "goal": "完成并验证",
            "acceptance": ["测试通过"],
            "non_goals": [],
            "clarifications": [],
        },
        plan={
            "scope": ["."],
            "constraints": ["不修改公开接口"],
            "checks": [
                {
                    "name": "测试",
                    "profile": "python",
                    "strategy": "unit",
                    "command": "pytest",
                    "acceptance": [1],
                }
            ],
        },
        candidate="2" * 40,
        diff="+fixture change",
        history=[
            {
                "round": 1,
                "candidate": "2" * 40,
                "summary": "通过 E2E 种子数据",
                "checks": [],
                "review": {"findings": []},
            }
        ],
    )


def main() -> None:
    port = int(os.environ.get("SHUTTLE_LIVE_PORT", "8765"))
    with tempfile.TemporaryDirectory(prefix="shuttle-live-") as directory:
        home = Path(directory) / "home"
        seed(home)

        # The UI checks dependency readiness. Keep this local E2E independent
        # from Claude, Docker availability, GitHub, and credentials.
        agent.diagnostics = lambda: {
            "sdk": {"ok": True, "message": "Local E2E"},
            "docker": {"ok": True, "message": "Local E2E"},
        }
        repository.github_diagnostics = lambda: {"ok": True, "message": "Local E2E"}
        dist = REPOSITORY_ROOT / "web" / "dist"
        if not dist.is_dir():
            raise RuntimeError(f"Production frontend dist is missing: {dist}")
        uvicorn.run(
            create_app(home, web_dist=dist),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )


if __name__ == "__main__":
    main()
