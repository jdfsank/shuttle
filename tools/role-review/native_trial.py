"""Execute one preset on behalf of an independent Codex subagent. No model is launched."""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    subject = Path(sys.argv[1]).resolve()
    round_dir = Path(sys.argv[2]).resolve()
    role = sys.argv[3]
    if role not in {"novice", "pm", "dev", "qa", "release"}:
        raise ValueError(role)
    folder = round_dir / role
    folder.mkdir(exist_ok=False)
    registry = round_dir / "full-regression/regression.json"
    for _ in range(180):
        if registry.is_file():
            gate = json.loads(registry.read_text())
            if gate["status"] != "PASS":
                raise RuntimeError("Full regression gate failed")
            break
        time.sleep(1)
    else:
        raise RuntimeError("Full regression gate has not finished")
    print(
        "Full regression: PASS",
        [(s["suite"], s["exit_code"]) for s in gate["stages"]],
        flush=True,
    )
    record = {"role": role, "subject": str(subject), "start": now()}
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("run.py")), role],
        cwd=subject,
        env={
            **os.environ,
            "PYTHONPATH": str(subject / "backend"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
    )
    record.update(
        end=now(), exit_code=result.returncode, output=result.stdout + result.stderr
    )
    (folder / "trial.json").write_text(json.dumps(record, ensure_ascii=False, indent=2))
    print(record["output"], flush=True)
    sys.exit(result.returncode)
