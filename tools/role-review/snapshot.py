from pathlib import Path
import os, shutil, subprocess, sys

project = Path(sys.argv[1]).resolve()
base = Path(__file__).resolve().parent.parent
dst = Path(sys.argv[2]).resolve()
dst.mkdir()
for folder in ["backend/shuttle", "backend/tests", "web/src", "web/tests", "web/live"]:
    shutil.copytree(
        project / folder,
        dst / folder,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
for f in [
    "README.md",
    "LICENSE",
    "pyproject.toml",
    "uv.lock",
    "web/package.json",
    "web/package-lock.json",
    "web/index.html",
    "web/tsconfig.json",
    "web/tsconfig.app.json",
    "web/vite.config.ts",
    "web/playwright.config.ts",
    "web/playwright.live.config.ts",
]:
    shutil.copy2(project / f, dst / f)
(dst / "web/node_modules").symlink_to(
    project / "web/node_modules", target_is_directory=True
)
node = Path(os.environ.get("SHUTTLE_NODE") or shutil.which("node") or "node")
for args in [
    ["node_modules/typescript/bin/tsc", "-b"],
    ["node_modules/vite/bin/vite.js", "build"],
]:
    subprocess.run([str(node), *args], cwd=dst / "web", check=True)
print(dst)
