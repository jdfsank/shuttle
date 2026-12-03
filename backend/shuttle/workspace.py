"""Trusted Git operations on private, disposable task checkouts."""

import os
import re
import subprocess
from pathlib import Path, PurePosixPath


def git(root: Path, *args: str, data=None, binary=False):
    env = {
        "PATH": os.defpath + os.pathsep + "/usr/local/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_AUTHOR_NAME": "Shuttle",
        "GIT_COMMITTER_NAME": "Shuttle",
        "GIT_AUTHOR_EMAIL": "shuttle@localhost",
        "GIT_COMMITTER_EMAIL": "shuttle@localhost",
    }
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "commit.gpgSign=false",
        "-C",
        str(root),
        *args,
    ]
    result = subprocess.run(
        cmd, input=data, capture_output=True, timeout=120, env=env, check=False
    )
    if result.returncode:
        raise ValueError(
            "Git: " + result.stderr.decode(errors="replace").strip()[:1200]
        )
    return result.stdout if binary else result.stdout.decode(errors="replace").strip()


def checkout(source: Path, revision: str, dest: Path):
    git(
        dest.parent,
        "clone",
        "--quiet",
        "--no-local",
        "--no-checkout",
        "--",
        str(source),
        str(dest),
    )
    # Detached candidates may only be advertised by our private refs.
    git(dest, "fetch", "--quiet", "--no-tags", "--", str(source), revision)
    git(dest, "checkout", "--quiet", "--detach", revision)


def changed(root, base, tip=None):
    args = ["diff", "--no-renames", "--name-only", "-z"]
    args.extend([base, tip] if tip else ["--cached", base])
    return [p.decode() for p in git(root, *args, binary=True).split(b"\0") if p]


def in_scope(path, scope):
    return any(
        s == "." or path == s or path.startswith(s.rstrip("/") + "/") for s in scope
    )


def record_candidate(root, vault, base, scope):
    git(root, "add", "-A", "--", ".")
    paths = changed(root, base)
    outside = [p for p in paths if not in_scope(p, scope)]
    if outside:
        raise ValueError("修改超出已确认范围：" + ", ".join(outside[:12]))
    if not paths:
        raise ValueError("候选版本与基线相同，没有可以验证的改动。")
    if git(root, "diff", "--cached", "--name-only"):
        git(root, "commit", "--quiet", "-m", "Implement approved Shuttle task")
    tip = git(root, "rev-parse", "HEAD")
    git(
        vault,
        "fetch",
        "--quiet",
        "--no-tags",
        "--",
        str(root),
        f"{tip}:refs/shuttle/candidates/{tip}",
    )
    return tip


def diff_text(root, base, tip):
    return git(
        root, "diff", "--no-ext-diff", "--no-textconv", base, tip, "--", binary=True
    ).decode(errors="replace")


def source_file(root: Path, relative: str):
    path = PurePosixPath(relative)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or any(name.lower() == ".git" for name in path.parts)
    ):
        raise ValueError("无效的源码路径")
    location = root / path
    if not location.resolve().is_relative_to(root.resolve()) or any(
        (root / parent).is_symlink() for parent in (path, *path.parents)
    ):
        raise ValueError("源码路径不能穿越符号链接")
    return location


def gate_paths(root, base, tip, checks):
    declared = {
        path
        for check in checks
        for path in check.get("baseline_files", [])
        if isinstance(path, str)
    }
    protected = []
    for raw in changed(root, base, tip):
        path = PurePosixPath(raw)
        name = path.name.lower()
        relevant = (
            any(
                x.lower() in ("tests", "test", "e2e", "__tests__")
                for x in path.parts
            )
            or re.search(r"(^test_|[._](test|spec)[._]|_test\.py$)", name)
            or name
            in {
                "package.json",
                "pyproject.toml",
                "tox.ini",
                "pytest.ini",
                "setup.cfg",
                "conftest.py",
                "makefile",
                "review.md",
                "claude.md",
                "agents.md",
            }
            or name.startswith(("playwright.config.", "vitest.config.", "jest.config."))
            or raw in declared
        )
        if relevant and git(
            root, "--literal-pathspecs", "ls-tree", base, "--", raw
        ):
            protected.append(raw)
    return protected


def validate_baseline_files(root, base, checks):
    for check in checks:
        for path in check.get("baseline_files", []):
            entry = git(
                root,
                "--literal-pathspecs",
                "ls-tree",
                "-z",
                base,
                "--",
                path,
                binary=True,
            )
            record = entry.split(b"\0", 1)[0]
            metadata, separator, _ = record.partition(b"\t")
            fields = metadata.split()
            if (
                not separator
                or len(fields) < 2
                or fields[0] not in {b"100644", b"100755"}
                or fields[1] != b"blob"
            ):
                raise ValueError(f"基线验收文件不存在或不是普通文件：{path}")


def restore_gates(root, base, paths):
    # Git restores both file mode and contents from the imported base.
    if paths:
        git(
            root,
            "--literal-pathspecs",
            "restore",
            "--source",
            base,
            "--worktree",
            "--",
            *paths,
        )


def baseline_review_rules(root, base, tip):
    paths = {"REVIEW.md", "AGENTS.md", "CLAUDE.md"}
    for name in changed(root, base, tip):
        for parent in PurePosixPath(name).parents:
            paths.add(str(parent / "REVIEW.md"))
    rules = []
    remaining = 32_000
    for path in sorted(paths, key=lambda p: (p.count("/"), p)):
        entry = git(root, "--literal-pathspecs", "ls-tree", base, "--", path)
        if not entry.startswith(("100644 blob ", "100755 blob ")):
            continue
        spec = f"{base}:{path}"
        size = int(git(root, "cat-file", "-s", spec))
        if size > remaining:
            continue
        rules.append({"path": path, "text": git(root, "show", spec)})
        remaining -= size
    return rules
