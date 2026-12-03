import sys, shutil, os
from pathlib import Path
from shuttle.app import create_app
from shuttle import agent, repository
from shuttle.store import Store
import uvicorn

base = Path(os.environ["ROLE_OUTPUT"])
mode = sys.argv[1]
home = base / mode
if mode in ("pm", "dev"):
    store = Store(home)
    sample = home / "repos" / "orders"
    fixtures = Path.cwd() / "backend/tests/fixtures/graph"
    shutil.copytree(
        fixtures,
        sample,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    repo = store.add_repo(
        {
            "id": "orders",
            "url": "https://github.com/example/orders",
            "name": "orders",
            "branch": "main",
            "commit": "0" * 40,
        }
    )
    item = store.new_task(repo, "让客服按日期导出已付款订单，供月末对账。", None)
    store.update(
        item["id"],
        status="awaiting_goal",
        goal={
            "goal": "按日期导出已付款订单。",
            "acceptance": ["导出指定日期范围内的已付款订单。"],
            "non_goals": ["导出退款记录。"],
            "clarifications": [{"question": "边界日期按哪个时区计算？", "answer": ""}],
        },
    )

    async def local_plan(root, goal, context):
        return {
            "scope": ["orders.py"],
            "constraints": ["使用已确认时区"],
            "checks": [
                {
                    "name": "订单日期边界",
                    "command": "python -m unittest",
                    "profile": "python",
                    "strategy": "unit",
                    "acceptance": list(range(1, len(goal["acceptance"]) + 1)),
                }
            ],
        }

    if mode == "dev":

        async def graph_goal(*args):
            return {"goal": "补充说明", "acceptance": ["列表有说明"]}

        agent.propose_goal = graph_goal
    agent.propose_plan = local_plan
    agent.diagnostics = lambda: {
        "sdk": {"ok": True, "message": "本地产品走查替身"},
        "docker": {"ok": True, "message": "产品走查"},
    }
    repository.github_diagnostics = lambda: {"ok": False, "message": "本地样例"}
uvicorn.run(
    create_app(home, web_dist=Path.cwd() / "web/dist"),
    host="127.0.0.1",
    port=int(os.environ["ROLE_PORT"]),
    log_level="warning",
)
