"""Combine the full regression run and five independent native subagent verdicts."""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def collect(folder, names):
    roles = ("novice", "pm", "dev", "qa", "release")
    assert len(names) == len(roles) and len(set(names)) == len(roles)
    suite = json.loads((folder / "full-regression/regression.json").read_text())
    assert suite["status"] == "PASS" and all(
        s["exit_code"] == 0 for s in suite["stages"]
    )
    judgments = {}
    for role, name in zip(roles, names):
        vfile = folder / role / "verdict.json"
        verdict = json.loads(vfile.read_text())
        trial = json.loads((folder / role / "trial.json").read_text())
        assert trial["role"] == role and trial["output"] and verdict.get("evidence")
        outcome = verdict["verdict"]
        if outcome == "PASS" and (
            verdict["issues"]
            or trial["exit_code"] != 0
            or "Role probes complete " + role not in trial["output"]
        ):
            outcome = "BLOCKED"
        record = {
            "protocol": "native_subagents_preset_tasks_and_all_known_regressions",
            "role": role,
            "session": name,
            "agent_kind": "native Codex subagent",
            "session_identifier": "canonical task name from collaboration.spawn_agent",
            "fork_turns": "none",
            "start": trial["start"],
            "end": datetime.fromtimestamp(
                vfile.stat().st_mtime, timezone.utc
            ).isoformat(),
            "calls": [
                {
                    "tool": "run_trial",
                    "exit_code": trial["exit_code"],
                    "output": trial["output"],
                }
            ],
            "agent_verdict": verdict["verdict"],
            "verdict": outcome,
            "evidence": verdict["evidence"],
            "issues": verdict["issues"],
            "limitations": verdict["limitations"],
        }
        (folder / (role + ".json")).write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n"
        )
        judgments[role] = outcome
    print(folder.name, judgments)
    return all(v == "PASS" for v in judgments.values())


if __name__ == "__main__":
    sys.exit(0 if collect(Path(sys.argv[1]), sys.argv[2:]) else 2)
