import json, sys
from pathlib import Path

folders = [Path(v) for v in sys.argv[1:]]
if len(folders) != 3:
    raise SystemExit("请按时间顺序传入三个连续轮次的目录")
roles = ("novice", "pm", "dev", "qa", "release")
agents = set()
snapshots = set()
for folder in folders:
    result = json.loads((folder / "full-regression" / "regression.json").read_text())
    assert (
        result["status"] == "PASS"
        and len(result["stages"]) == 3
        and all(t["exit_code"] == 0 for t in result["stages"])
    )
    for role in roles:
        receipt = json.loads((folder / (role + ".json")).read_text())
        trial = json.loads((folder / role / "trial.json").read_text())
        assert receipt["role"] == role and receipt["fork_turns"] == "none"
        assert (
            receipt["agent_kind"] == "native Codex subagent"
            and receipt["session"] not in agents
        )
        assert (
            receipt["verdict"] == receipt["agent_verdict"] == "PASS"
            and not receipt["issues"]
        )
        assert trial["exit_code"] == 0
        agents.add(receipt["session"])
        snapshots.add(trial["subject"])
assert len(agents) == 15 and len(snapshots) == 1
print("连续三轮五个角色均通过，共 15 个原生独立子代理。")
