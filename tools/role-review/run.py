"""Exercise one role against the supplied candidate, with a fresh database, browser and git fixtures."""

from pathlib import Path
import shutil
import json, os, socket, subprocess, sys, tempfile, time, urllib.request

bench = Path(__file__).resolve().parent
subject = Path.cwd()
assert (subject / "backend/shuttle/app.py").exists()
role = sys.argv[1]
out = Path(tempfile.mkdtemp(prefix="shuttle-role-" + role + "-"))
node = Path(os.environ.get("SHUTTLE_NODE") or shutil.which("node") or "node")
python = Path(sys.executable)
env = {
    **os.environ,
    "PATH": str(node.parent) + ":" + os.environ["PATH"],
    "PYTHONPATH": str(subject / "backend"),
    "PYTHONDONTWRITEBYTECODE": "1",
    "ROLE_OUTPUT": str(out),
    "ROLE_CASE": role,
    "SHUTTLE_BROWSER": "chrome",
}
print("Role", role, "Output", out, "Subject", subject, flush=True)


def run(cmd, cwd=subject):
    subprocess.run([str(x) for x in cmd], env=env, cwd=cwd, check=True)


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pw(*files):
    w = subject / "web"
    cfg = out / "playwright.cjs"
    p = port()
    address = "http://127.0.0.1:" + str(p)
    cfg.write_text(
        "module.exports = "
        + json.dumps(
            {
                "testDir": str(w / "tests"),
                "outputDir": str(out / "pw-out"),
                "workers": 1,
                "reporter": "list",
                "projects": [
                    {
                        "name": name,
                        "use": {
                            "viewport": {"width": width, "height": height},
                            "channel": "chrome",
                            "baseURL": address,
                        },
                    }
                    for name, width, height in [
                        ("desktop", 1440, 1000),
                        ("narrow", 390, 844),
                    ]
                ],
            }
        )
        + ";"
    )
    with (out / "front.log").open("w") as sink:
        svc = subprocess.Popen(
            [
                str(python),
                "-m",
                "http.server",
                str(p),
                "--bind",
                "127.0.0.1",
                "--directory",
                str(w / "dist"),
            ],
            env=env,
            stdout=sink,
            stderr=sink,
        )
        try:
            wait(address)
            run(
                [
                    node,
                    w / "node_modules/@playwright/test/cli.js",
                    "test",
                    "-c",
                    cfg,
                    *files,
                ],
                w,
            )
        finally:
            svc.terminate()
            svc.wait()


def wait(address):
    for _ in range(120):
        try:
            with urllib.request.urlopen(address, timeout=0.5) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server failed " + address)


def live(mode):
    p = port()
    env["ROLE_PORT"] = str(p)
    with (out / "server.log").open("w") as sink:
        svc = subprocess.Popen(
            [str(python), str(bench / "serve.py"), mode],
            env=env,
            stdout=sink,
            stderr=sink,
        )
        try:
            wait("http://127.0.0.1:" + str(p) + "/api/repos")
            if mode == "dev":
                run([node, bench / "graph-live.cjs"])
            else:
                run([node, bench / "browser.cjs", mode])
        finally:
            svc.terminate()
            svc.wait()


def pytest(*items):
    run(
        [
            python,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *["backend/tests/" + f for f in items],
        ]
    )


if role == "novice":
    pw("import-recovery.spec.ts")
    live("public")
elif role == "pm":
    live("pm")
    pw("goal-approval-state.spec.ts", "publish-confirmation.spec.ts")
elif role == "dev":
    drf_cases = sorted(p.name for p in (subject / "backend/tests").glob("test_drf*.py"))
    django_cases = sorted(
        p.name for p in (subject / "backend/tests").glob("test_django*.py")
    )
    pytest(
        "test_analysis.py",
        "test_framework_smoke.py",
        "test_default_router_root.py",
        "test_js_request_methods.py",
        *django_cases,
        *drf_cases,
    )
    run([python, bench / "router.py"])
    pw(*sorted(f.name for f in (subject / "web/tests").glob("graph*.spec.ts")))
    live("dev")
elif role == "qa":
    pytest(
        "test_acceptance_gates.py",
        "test_workflow.py::test_candidate_cannot_weaken_its_tests",
    )
    pw("verification-evidence.spec.ts")
    run([python, bench / "flow.py"])
elif role == "release":
    pytest("test_publication_details.py", "test_repository.py")
    pw("publish-confirmation.spec.ts")
    run([python, bench / "flow.py"])
else:
    raise ValueError(role)
print("Role probes complete", role, flush=True)
