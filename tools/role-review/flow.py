import json, shlex, time
from pathlib import Path
from fastapi.testclient import TestClient
from shuttle import agent, repository
from shuttle.app import create_app
from shuttle.workspace import git, checkout

import tempfile, os

base = Path(tempfile.mkdtemp(prefix="role-docker-", dir=os.environ.get("ROLE_OUTPUT")))
root = base / "audit-work"
root.mkdir()
bare = base / "audit.git"
git(root, "init", "-b", "main")
(root / "service").mkdir()
(root / "service/main.py").write_text("def status():\n    return 'old'\n")
(root / "checks").mkdir()
(root / "checks/verify.py").write_text(
    "from service.main import status\nassert status() == 'old', 'legacy query changed'\n"
)
git(root, "add", ".")
git(root, "commit", "-m", "Initial service")
git(base, "clone", "--bare", str(root), str(bare))


def local_import(url, branch, dest):
    rev = git(bare, "rev-parse", "refs/heads/main")
    checkout(bare, rev, dest)
    return {"url": url, "branch": "main", "commit": rev}


repository.import_repo = local_import
repository._github_parts = lambda url: ("demo", "status-app", str(bare))
repository._keychain_credential = lambda: ("demo", "local-stub")
payloads = []


def local_github(url, token, method="GET", payload=None):
    if "/branches/" in url:
        return {"commit": {"sha": git(bare, "rev-parse", "refs/heads/main")}}
    if "/pulls?" in url:
        return []
    if method == "POST" and url.endswith("/pulls"):
        payloads.append(payload)
        return {"html_url": "https://example.invalid/pull/1"}
    if url.endswith("/repos/demo/status-app"):
        return {}
    raise ValueError(url)


repository._github_api = local_github


async def goal(*args):
    return {
        "goal": "添加服务就绪查询。",
        "acceptance": ["原查询仍可用。", "新增查询返回约定值。"],
        "non_goals": [],
        "clarifications": [{"question": "状态值采用哪种拼写？", "answer": ""}],
    }


runpy = """import runpy; route=runpy.run_path('service/main.py'); get=route.get"""
module = """import sys; sys.path.insert(0,'service'); import main; get=vars(main).get"""
assertions = """; assert get('status')()=='old'; assert 'route' in {k for k in ['route'] if get(k)}, 'route missing'; assert get('route')()=='ready'; print('old and ready OK')"""


async def plan(_root, goal, ctx):
    if "独立验收" in ctx["request"]:
        return {
            "scope": ["service/main.py", "checks/verify.py"],
            "constraints": [],
            "checks": [
                {
                    "name": "基线对照",
                    "command": "python -m checks.verify",
                    "baseline_files": ["checks/verify.py"],
                    "acceptance": [1, 2],
                    "profile": "python",
                    "strategy": "integration",
                    "timeout_seconds": 45,
                }
            ],
        }
    initializer = runpy if "按路径" in ctx["request"] else module
    return {
        "scope": ["service/main.py"],
        "constraints": ["保留原查询。"],
        "checks": [
            {
                "name": "就绪查询兼容性",
                "command": "python -c " + shlex.quote(initializer + assertions),
                "acceptance": [1, 2],
                "profile": "python",
                "strategy": "integration",
                "timeout_seconds": 45,
            }
        ],
    }


async def edit(root, goal, plan, *args):
    if "checks/verify.py" in plan["scope"]:
        (root / "service/main.py").write_text("def status(): return 'changed'\n")
        (root / "checks/verify.py").write_text(
            "from service.main import status\nassert status() == 'changed'\n"
        )
        return {"summary": "对照候选更换旧返回值与测试期望。", "needs_replan": False}
    (root / "service/main.py").write_text(
        "def status():\n    return 'old'\n\ndef route():\n    return 'ready'\n"
    )
    return {"summary": "新增就绪查询。", "needs_replan": False}


async def review(*args):
    return {"findings": []}


agent.propose_goal = goal
agent.propose_plan = plan
agent.implement = edit
agent.review = review
target_home = base / "audited"


def wait(client, path, states):
    until = time.monotonic() + 125
    while time.monotonic() < until:
        obj = client.get(path).json()
        if obj["status"] in states:
            return obj
        time.sleep(0.2)
    raise RuntimeError(obj)


decision = os.environ.get("ROLE_DECISION") or "为兼容现有看板，使用全小写 ready。"
with TestClient(create_app(target_home), base_url="http://127.0.0.1") as c:
    repo = c.post(
        "/api/repos", json={"url": "https://github.com/demo/status-app"}
    ).json()
    for label in ["按路径加载", "按模块加载"]:
        t = c.post(
            "/api/tasks",
            json={"repo_id": repo["id"], "request": label + "验证新增查询"},
        ).json()
        path = "/api/tasks/" + t["id"]
        t = wait(c, path, {"awaiting_goal"})
        g = t["goal"]
        g["clarifications"][0]["answer"] = decision
        c.post(
            path + "/goal", json={"goal": g, "version": t["version"]}
        ).raise_for_status()
        t = wait(c, path, {"awaiting_plan"})
        c.post(
            path + "/plan", json={"plan": t["plan"], "version": t["version"]}
        ).raise_for_status()
        t = wait(c, path, {"ready", "blocked"})
        print(
            label,
            t["status"],
            [
                (
                    r["round"],
                    r["checks"][0]["status"],
                    r["checks"][0].get("exit_code"),
                    r["checks"][0]["log"][-700:],
                )
                for r in t["history"]
            ],
            flush=True,
        )
        assert t["status"] == "ready" and len(t["history"]) == 1
        check = t["history"][0]["checks"][0]
        assert (
            check["exit_code"] == 0
            and check["verification"]["baseline"] is None
            and not check["verification"]["restored_files"]
        )
    (root / "RELEASE.md").write_text("Upstream independent change\n")
    git(root, "add", "RELEASE.md")
    git(root, "commit", "-m", "Independent release note")
    git(root, "push", str(bare), "main")
    base_before = t["base"]
    c.post(path + "/publish", json={"version": t["version"]}).raise_for_status()
    t = wait(c, path, {"ready", "blocked", "published"})
    print(
        "FIRST PUBLISH",
        t["status"],
        len(t["history"]),
        t["base"] != base_before,
        "PR count",
        len(payloads),
        flush=True,
    )
    assert t["status"] == "ready" and len(t["history"]) == 2 and not payloads
    print("Reconfirmation", t.get("publish_reconfirmation"), flush=True)
    assert (
        t["publish_reconfirmation"]["validated_round"] == 2
        and t["publish_reconfirmation"]["previous_base"] == base_before
    )
    c.post(path + "/publish", json={"version": t["version"]}).raise_for_status()
    t = wait(c, path, {"published", "blocked"})
    print(
        "SECOND PUBLISH",
        t["status"],
        "draft,base",
        payloads[0]["draft"],
        payloads[0]["base"],
        "remote matches candidate",
        git(bare, "rev-parse", "refs/heads/" + payloads[0]["head"]) == t["candidate"],
        "decision in body",
        decision in payloads[0]["body"],
        flush=True,
    )
    assert (
        t["status"] == "published"
        and decision in payloads[0]["body"]
        and payloads[0]["draft"]
        and payloads[0]["base"] == "main"
    )
    assert git(bare, "rev-parse", "refs/heads/" + payloads[0]["head"]) == t["candidate"]
    (base / "request.json").write_text(
        json.dumps(payloads[0], ensure_ascii=False, indent=2)
    )

    if os.environ.get("ROLE_CASE") == "qa":
        t = c.post(
            "/api/tasks", json={"repo_id": repo["id"], "request": "独立验收对照"}
        ).json()
        path = "/api/tasks/" + t["id"]
        t = wait(c, path, {"awaiting_goal"})
        g = t["goal"]
        g["clarifications"][0]["answer"] = decision
        c.post(
            path + "/goal", json={"goal": g, "version": t["version"]}
        ).raise_for_status()
        t = wait(c, path, {"awaiting_plan"})
        c.post(
            path + "/plan", json={"plan": t["plan"], "version": t["version"]}
        ).raise_for_status()
        t = wait(c, path, {"blocked", "ready"})
        check = t["history"][-1]["checks"][0]
        stages = check["verification"]
        print(
            "CONTROL",
            t["status"],
            "rounds",
            len(t["history"]),
            "overall",
            check["status"],
            check["exit_code"],
            "candidate",
            stages["candidate"]["status"],
            stages["candidate"]["exit_code"],
            "baseline",
            stages["baseline"]["status"],
            stages["baseline"]["exit_code"],
            "restored_files",
            stages["restored_files"],
            flush=True,
        )
        assert (
            t["status"] == "blocked"
            and check["status"] == "failed"
            and check["exit_code"] == 1
        )
        assert (
            stages["restored_files"] == ["checks/verify.py"]
            and stages["candidate"]["exit_code"] == 0
            and stages["baseline"]["exit_code"] == 1
            and "legacy query changed" in stages["baseline"]["log"]
        )
