"""Exercise the public API with real Git snapshots and controlled external services."""

import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from shuttle import agent, repository, runner
from shuttle.app import create_app
from shuttle.store import Store
from shuttle.workspace import checkout, git

GOAL = {"goal": "支持按状态筛选", "acceptance": ["请求返回匹配的行", "刷新恢复状态"]}
PLAN = {
    "scope": ["list.py", "test_list.py"],
    "constraints": ["保留旧链接"],
    "checks": [
        {
            "name": "API",
            "profile": "python",
            "strategy": "integration",
            "command": "pytest",
            "acceptance": [1],
        },
        {
            "name": "窄屏",
            "profile": "playwright",
            "strategy": "e2e",
            "command": "npm test",
            "acceptance": [2],
        },
    ],
}


def wait(client, key, states):
    until = time.monotonic() + 15
    while time.monotonic() < until:
        row = client.get("/api/tasks/" + key).json()
        if row["status"] in states:
            return row
        time.sleep(0.025)
    pytest.fail(f"Unexpected final task state: {row}")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-b", "main")
    (upstream / "list.py").write_text("rows = []\n")
    (upstream / "test_list.py").write_text("assert 42\n")
    git(upstream, "add", ".")
    git(upstream, "commit", "-m", "baseline")

    def import_local(url, branch, dest):
        commit = git(upstream, "rev-parse", "HEAD")
        checkout(upstream, commit, dest)
        return {"url": url, "branch": "main", "commit": commit}

    monkeypatch.setattr(repository, "import_repo", import_local)

    async def goal(*args):
        return GOAL

    async def plan(*args):
        return PLAN

    async def edit(root, *args):
        (root / "list.py").write_text("rows = ['ready']\n")
        return {"summary": "新增状态筛选", "needs_replan": False}

    async def review(*args):
        return {"findings": []}

    async def verify(root, check):
        return {"status": "passed", "log": "checked " + check["command"]}

    monkeypatch.setattr(agent, "propose_goal", goal)
    monkeypatch.setattr(agent, "propose_plan", plan)
    monkeypatch.setattr(agent, "implement", edit)
    monkeypatch.setattr(agent, "review", review)
    monkeypatch.setattr(runner, "verify", verify)
    return tmp_path / "home", upstream


@contextmanager
def workbench(home):
    with TestClient(create_app(home), base_url="http://127.0.0.1") as client:
        yield client


def begin(client):
    repo = client.post(
        "/api/repos", json={"url": "https://github.com/jdfsank/shuttle"}
    ).json()
    row = client.post(
        "/api/tasks", json={"repo_id": repo["id"], "request": "添加筛选"}
    ).json()
    return wait(client, row["id"], {"awaiting_goal"})


def align(client):
    t = begin(client)
    path = "/api/tasks/" + t["id"]
    body = {"version": t["version"], "goal": GOAL}
    assert client.post(path + "/goal", json=body).status_code == 202
    assert client.post(path + "/goal", json=body).status_code == 409
    t = wait(client, t["id"], {"awaiting_plan"})
    incomplete = {**PLAN, "checks": PLAN["checks"][:1]}
    assert (
        client.post(
            path + "/plan", json={"version": t["version"], "plan": incomplete}
        ).status_code
        == 422
    )
    assert (
        client.post(
            path + "/plan", json={"version": t["version"], "plan": PLAN}
        ).status_code
        == 202
    )
    return path, t["id"]


def test_workflow_publication_and_persistence(lab, monkeypatch):
    home, _ = lab
    pubs = []

    def publish(*args):
        pubs.append(args)
        return {"url": "https://github.com/jdfsank/shuttle/pull/123"}

    monkeypatch.setattr(repository, "publish", publish)
    with workbench(home) as c:
        path, key = align(c)
        t = wait(c, key, {"ready", "blocked"})
        assert t["status"] == "ready", t["error"]
        assert [a["kind"] for a in t["approvals"]] == ["goal", "plan"]
        assert t["candidate"] != t["base"] and "+rows = ['ready']" in t["diff"]
        assert [s["profile"] for s in t["history"][0]["checks"]] == [
            "python",
            "playwright",
        ]
        assert not pubs
        assert c.get("/api/tasks?status=ready&page=2&page_size=1").json()["total"] == 1
        assert c.get("/api/tasks?status=blocked").json()["total"] == 0
    with workbench(home) as c:
        assert c.get(path).json()["version"] == t["version"]
        assert (
            c.post(path + "/publish", json={"version": t["version"]}).status_code == 202
        )
        done = wait(c, key, {"published", "blocked"})
        assert done["status"] == "published", done["error"]
        assert len(pubs) == 1 and pubs[0][-1] == t["candidate"]
        assert (
            c.post(path + "/publish", json={"version": t["version"]}).status_code == 409
        )


def test_blocks_out_of_scope_and_local_origin(lab, monkeypatch):
    async def edit(root, *args):
        (root / "unapproved.py").write_text("x=1")
        return {"summary": "edit", "needs_replan": False}

    monkeypatch.setattr(agent, "implement", edit)
    with workbench(lab[0]) as c:
        assert (
            c.post(
                "/api/repos", headers={"Origin": "https://remote.invalid"}, json={}
            ).status_code
            == 403
        )
        path, key = align(c)
        t = wait(c, key, {"blocked"})
        assert "unapproved.py" in t["error"] and t["candidate"] is None
        assert (
            c.post(path + "/publish", json={"version": t["version"]}).status_code == 409
        )
        assert (
            c.get(
                f"/api/repos/{t['repo_id']}/source",
                params={"path": "../shuttle.sqlite3"},
            ).status_code
            == 422
        )


def test_candidate_cannot_weaken_its_tests(lab, monkeypatch):
    async def edit(root, *args):
        (root / "test_list.py").write_text("assert True\n")
        return {"summary": "test changed", "needs_replan": False}

    async def verify(root, check):
        return {
            "status": "passed"
            if "True" in (root / "test_list.py").read_text()
            else "failed",
            "log": "rule",
        }

    monkeypatch.setattr(agent, "implement", edit)
    monkeypatch.setattr(runner, "verify", verify)
    with workbench(lab[0]) as c:
        _, key = align(c)
        t = wait(c, key, {"blocked"})
        assert len(t["history"]) == 3 and t["retry_stage"] == "aligning_plan"
        assert "基线验收规则" in t["history"][-1]["checks"][0]["log"]


def test_stale_base_revalidates_before_second_publish(lab, monkeypatch):
    home, upstream = lab
    calls = []

    def publish(*args):
        calls.append(args)
        if len(calls) == 1:
            (upstream / "other.py").write_text("external = True")
            git(upstream, "add", ".")
            git(upstream, "commit", "-m", "concurrent push")
            raise repository.StaleBase("advanced")
        return {"url": "https://github.com/jdfsank/shuttle/pull/123"}

    monkeypatch.setattr(repository, "publish", publish)
    with workbench(home) as c:
        path, key = align(c)
        t = wait(c, key, {"ready"})
        c.post(path + "/publish", json={"version": t["version"]})
        new = wait(c, key, {"ready", "blocked"})
        assert new["status"] == "ready", new["error"]
        assert new["base"] != t["base"] and new["candidate"] != t["candidate"]
        assert len(calls) == 1 and len(new["history"]) == 2
        c.post(path + "/publish", json={"version": new["version"]})
        assert wait(c, key, {"published"})["pr_url"]


def test_recover_interrupted_task(lab):
    home, _ = lab
    with workbench(home) as c:
        repo = c.post(
            "/api/repos", json={"url": "https://github.com/jdfsank/shuttle"}
        ).json()
    s = Store(home)
    t = s.new_task(repo, "请调整列表", None)
    with workbench(home) as c:
        recovered = c.get("/api/tasks/" + t["id"]).json()
        assert (
            recovered["retry_stage"] == "aligning_goal"
            and recovered["status"] == "blocked"
        )


def test_revise_blocked_configuration_preserves_candidate(lab, monkeypatch):
    async def unavailable(root, check):
        return {"status": "blocked", "log": "image is unavailable"}

    monkeypatch.setattr(runner, "verify", unavailable)
    with workbench(lab[0]) as client:
        path, key = align(client)
        blocked = wait(client, key, {"blocked"})
        assert blocked["history"][-1]["review"]["status"] == "not_run"
        revised = client.post(
            path + "/revise-plan", json={"version": blocked["version"]}
        )
        assert revised.status_code == 200
        plan = revised.json()["plan"]
        plan["checks"][0]["environment"] = {"python_version": "3.11"}

        async def working(root, check):
            return {"status": "passed", "log": "configured profile executed"}

        monkeypatch.setattr(runner, "verify", working)
        client.post(
            path + "/plan", json={"version": revised.json()["version"], "plan": plan}
        ).raise_for_status()
        ready = wait(client, key, {"ready"})
        assert ready["candidate"] == blocked["candidate"]
        assert ready["history"][-1]["review"]["status"] == "completed"
        assert [entry["kind"] for entry in ready["approvals"]] == [
            "goal",
            "plan",
            "plan",
        ]


def test_goal_questions_and_immutable_approval(lab):
    with workbench(lab[0]) as client:
        task = begin(client)
        path = "/api/tasks/" + task["id"] + "/goal"
        goal = {
            **GOAL,
            "clarifications": [{"question": "旧链接采用哪种筛选？", "answer": ""}],
        }
        assert (
            client.post(
                path, json={"version": task["version"], "goal": goal}
            ).status_code
            == 422
        )
        goal["clarifications"][0]["answer"] = "所有状态"
        assert (
            client.post(
                path, json={"version": task["version"], "goal": goal}
            ).status_code
            == 202
        )
        complete = wait(client, task["id"], {"awaiting_plan"})
        assert (
            complete["approvals"][0]["document"]["clarifications"][0]["answer"]
            == "所有状态"
        )


@pytest.mark.parametrize(
    "baseline_files",
    [["."], ["checks"], ["test_lsit.py"], ["missing.py"]],
)
def test_invalid_baseline_file_is_rejected_before_plan_approval(
    lab, baseline_files
):
    home, upstream = lab
    checks = upstream / "checks"
    checks.mkdir()
    (checks / "step.py").write_text("print('check')\n")
    git(upstream, "add", ".")
    git(upstream, "commit", "-m", "add verification directory")

    with workbench(home) as client:
        task = begin(client)
        path = "/api/tasks/" + task["id"]
        assert (
            client.post(
                path + "/goal",
                json={"version": task["version"], "goal": GOAL},
            ).status_code
            == 202
        )
        awaiting_plan = wait(client, task["id"], {"awaiting_plan"})
        plan = {
            **PLAN,
            "checks": [
                {**PLAN["checks"][0], "baseline_files": baseline_files},
                PLAN["checks"][1],
            ],
        }

        response = client.post(
            path + "/plan",
            json={"version": awaiting_plan["version"], "plan": plan},
        )

        assert response.status_code == 422
        assert "基线验收文件" in str(response.json()["detail"])
        rejected = client.get(path).json()
        assert rejected["status"] == "awaiting_plan"
        assert [approval["kind"] for approval in rejected["approvals"]] == ["goal"]
        assert rejected["plan"] == awaiting_plan["plan"]
