import asyncio

from shuttle import repository
from shuttle.store import Store
from shuttle.workflow import Workflow, draft_body
from shuttle.workspace import git


def test_draft_body_includes_confirmed_clarifications_and_skips_unanswered():
    task = {
        "base": "a" * 40,
        "candidate": "b" * 40,
        "goal": {
            "goal": "更新状态",
            "acceptance": ["状态为 ready"],
            "clarifications": [
                {"question": "使用哪个状态？", "answer": "ready"},
                {"question": "是否包含其他状态？", "answer": "  "},
            ],
            "non_goals": [],
        },
        "history": [
            {
                "summary": "更新状态值",
                "checks": [],
                "review": {"findings": []},
            }
        ],
    }

    body = draft_body(task)

    assert "## 已确认的补充说明" in body
    assert "使用哪个状态？：ready" in body
    assert "是否包含其他状态？" not in body


def test_stale_base_refresh_records_reconfirmation_round(tmp_path, monkeypatch):
    home = tmp_path / "home"
    store = Store(home)
    vault = tmp_path / "vault"
    vault.mkdir()
    git(vault, "init", "-b", "main")
    (vault / "app.py").write_text("status = 'old'\n")
    git(vault, "add", ".")
    git(vault, "commit", "-m", "baseline")
    initial_base = git(vault, "rev-parse", "HEAD")
    (vault / "app.py").write_text("status = 'ready'\n")
    git(vault, "add", ".")
    git(vault, "commit", "-m", "candidate before refresh")
    initial_candidate = git(vault, "rev-parse", "HEAD")
    git(vault, "checkout", "--detach", initial_base)
    (vault / "release-note.txt").write_text("target advanced\n")
    git(vault, "add", ".")
    git(vault, "commit", "-m", "advance target")
    advanced_base = git(vault, "rev-parse", "HEAD")
    (vault / "app.py").write_text("status = 'ready'\n")
    git(vault, "add", ".")
    git(vault, "commit", "-m", "candidate after refresh")
    refreshed_candidate = git(vault, "rev-parse", "HEAD")

    repo = {
        "id": "repo-1",
        "url": "https://github.com/demo/repo",
        "branch": "main",
        "commit": initial_base,
        "path": str(tmp_path / "repo"),
    }
    store.add_repo(repo)
    task = store.new_task(repo, "更新状态", None)
    task = store.update(
        task["id"],
        status="publishing",
        base=initial_base,
        candidate=initial_candidate,
        goal={"goal": "更新状态", "acceptance": ["状态为 ready"]},
        plan={
            "scope": ["app.py"],
            "constraints": [],
            "checks": [
                {
                    "name": "单元测试",
                    "profile": "python",
                    "strategy": "unit",
                    "command": "pytest",
                    "acceptance": [1],
                }
            ],
        },
        history=[
            {
                "round": 1,
                "candidate": initial_candidate,
                "summary": "更新状态值",
                "checks": [],
                "review": {"findings": []},
            }
        ],
    )

    def stale_publish(*_args):
        raise repository.StaleBase("base advanced")

    monkeypatch.setattr(repository, "publish", stale_publish)
    workflow = Workflow(store)
    workflow.vault = lambda _item: vault

    async def verify(*_args):
        return {"status": "passed", "exit_code": 0, "log": "passed"}

    async def review(*_args):
        return {"findings": []}

    monkeypatch.setattr("shuttle.workflow.runner.verify", verify)
    monkeypatch.setattr("shuttle.workflow.agent.review", review)

    async def refresh(_item):
        updated = store.update(
            task["id"],
            status="running",
            base=advanced_base,
            candidate=refreshed_candidate,
        )
        await workflow.run(updated, verify_first=True)

    monkeypatch.setattr(workflow, "refresh", refresh)
    asyncio.run(workflow.publish(task))

    result = store.task(task["id"])
    assert result["status"] == "ready"
    assert result["publish_reconfirmation"] == {
        "reason": "base_advanced",
        "previous_base": initial_base,
        "base": advanced_base,
        "validated_round": 2,
    }
