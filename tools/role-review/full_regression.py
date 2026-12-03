"""Run the candidate's complete project regression suite for this acceptance round."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def run_suite(subject, output):
    output.mkdir(parents=True, exist_ok=False)
    python = Path(sys.executable)
    node = Path(os.environ.get("SHUTTLE_NODE") or shutil.which("node") or "node")
    web = subject / "web"
    env = {
        **os.environ,
        "PATH": str(node.parent) + os.pathsep + os.environ["PATH"],
        "PYTHONPATH": str(subject / "backend"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    stages = []

    def command(label, command, cwd):
        proc = subprocess.run(
            [str(v) for v in command],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=420,
        )
        log = proc.stdout + proc.stderr
        (output / (label + ".log")).write_text(log)
        row = {"suite": label, "exit_code": proc.returncode, "output": log}
        stages.append(row)
        print(
            label,
            log.strip().splitlines()[-1] if log.strip() else proc.returncode,
            flush=True,
        )
        if proc.returncode:
            raise RuntimeError(label + " failed")
        return row

    def browser(live):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        name = "live-browser" if live else "browser"
        project_names = (
            ["desktop-chrome", "narrow-chrome"]
            if live
            else ["desktop-chromium", "mobile-chromium"]
        )
        cfg = {
            "testDir": str(web / ("live" if live else "tests")),
            "workers": 2,
            "outputDir": str(output / (name + "-traces")),
            "reporter": [
                ["list"],
                ["json", {"outputFile": str(output / (name + ".json"))}],
            ],
            "projects": [
                {
                    "name": n,
                    "use": {
                        "browserName": "chromium",
                        "channel": "chrome",
                        "baseURL": url,
                        "viewport": {"width": w, "height": h},
                        "isMobile": n == project_names[1],
                        "hasTouch": n == project_names[1],
                    },
                }
                for n, w, h in [
                    (project_names[0], 1440, 1000),
                    (project_names[1], 390, 844),
                ]
            ],
        }
        config = output / (name + ".cjs")
        config.write_text("module.exports = " + json.dumps(cfg) + ";")
        service_cmd = (
            [python, subject / "backend/tests/serve_live.py"]
            if live
            else [
                python,
                "-m",
                "http.server",
                str(port),
                "--bind",
                "127.0.0.1",
                "--directory",
                web / "dist",
            ]
        )
        with (output / (name + "-server.log")).open("w") as log:
            service = subprocess.Popen(
                [str(v) for v in service_cmd],
                env={**env, "SHUTTLE_LIVE_PORT": str(port)},
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(150):
                    if service.poll() is not None:
                        raise RuntimeError(name + " service exited")
                    try:
                        with urllib.request.urlopen(
                            url + ("/api/repos" if live else "/"), timeout=1
                        ) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError(name + " service unavailable")
                row = command(
                    name,
                    [
                        node,
                        web / "node_modules/@playwright/test/cli.js",
                        "test",
                        "-c",
                        config,
                    ],
                    web,
                )
            finally:
                service.terminate()
                service.wait(timeout=10)
        report = json.loads((output / (name + ".json")).read_text())
        row["stats"] = report["stats"]
        skips = []

        def gather(suites):
            for suite in suites:
                gather(suite.get("suites", []))
                for spec in suite.get("specs", []):
                    for test in spec.get("tests", []):
                        if test.get("status") == "skipped":
                            skips.append((test["projectName"], spec["title"]))

        gather(report["suites"])
        expected = (
            set()
            if live
            else {
                (
                    "desktop-chromium",
                    "mobile keeps the empty state usable without horizontal overflow",
                ),
                (
                    "desktop-chromium",
                    "mobile graph and task detail fit the viewport after repository import",
                ),
                (
                    "mobile-chromium",
                    "a repository with no graph nodes still allows a task to be created",
                ),
            }
        )
        row["skips"] = skips
        if (
            set(skips) != expected
            or report["stats"]["flaky"]
            or report["stats"]["unexpected"]
            or not report["stats"]["expected"]
        ):
            raise RuntimeError(
                name + " coverage did not match the declared viewport cases"
            )

    status = "PASS"
    error = ""
    try:
        row = command(
            "backend",
            [python, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"],
            subject,
        )
        if " skipped" in row["output"] or " passed" not in row["output"]:
            raise RuntimeError("backend coverage incomplete")
        browser(False)
        browser(True)
    except Exception as exc:
        status = "FAIL"
        error = str(exc)
    record = {"status": status, "error": error, "stages": stages}
    (output / "regression.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2)
    )
    return record


if __name__ == "__main__":
    print(
        "Full regression result:",
        (result := run_suite(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))[
            "status"
        ],
        flush=True,
    )
    sys.exit(0 if result["status"] == "PASS" else 1)
