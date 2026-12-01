"""Disposable Docker runner for dependency bootstrap and offline checks."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any


PLAYWRIGHT_FALLBACK_IMAGE = "mcr.microsoft.com/playwright:v1.65.1-noble"
PROFILES = {"python", "node", "fullstack", "playwright"}
MAX_LOG_CHARS = 32_000
MAX_REPO_FILES = 30_000
MAX_REPO_BYTES = 2 * 1024 * 1024 * 1024
MAX_ARTIFACTS = 20
MAX_ARTIFACT_BYTES = 10 * 1024 * 1024
ARTIFACT_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
COPY_IGNORES = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    ".turbo",
    "coverage",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "playwright-report",
    "test-results",
    ".shuttle-cache",
}
PRIVATE_NAMES = {
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
}
PRIVATE_DIRS = {".ssh", ".aws", ".azure", ".kube", ".claude"}


class RunnerError(RuntimeError):
    """A safe, user-presentable runner error."""


def _safe_root(root: Path) -> Path:
    resolved = Path(root).expanduser().resolve(strict=True)
    if not resolved.is_dir():
        raise RunnerError("Repository root must be a directory")
    return resolved


def _docker_version() -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [
                "docker",
                "version",
                "--format",
                "{{.Client.Version}} / {{.Server.Version}}",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=4,
        )
    except FileNotFoundError:
        return False, "Docker CLI is not installed"
    except subprocess.TimeoutExpired:
        return False, "Docker did not respond in time"
    except OSError:
        return False, "Docker could not be started"
    version = result.stdout.strip()
    if result.returncode != 0 or not version:
        return False, "Docker daemon is unavailable"
    return True, version


def diagnostics() -> dict[str, Any]:
    """Return the runner's Docker readiness state."""
    ok, message = _docker_version()
    return {"ok": ok, "message": message}


def _is_private_name(name: str) -> bool:
    folded = name.casefold()
    return folded in {item.casefold() for item in PRIVATE_NAMES} or folded.startswith(
        ".env"
    )


def _ignore_names(_directory: str, names: list[str]) -> set[str]:
    ignored_dirs = {item.casefold() for item in COPY_IGNORES | PRIVATE_DIRS}
    ignored = {
        name
        for name in names
        if name.casefold() in ignored_dirs or _is_private_name(name)
    }
    return ignored


def _copy_repository(source: Path, destination: Path) -> None:
    count = 0
    total_bytes = 0
    for current, dirs, files in os.walk(source, followlinks=False):
        ignored_dirs = {item.casefold() for item in COPY_IGNORES | PRIVATE_DIRS}
        dirs[:] = [
            name
            for name in dirs
            if name.casefold() not in ignored_dirs and not _is_private_name(name)
        ]
        count += len(files)
        if count > MAX_REPO_FILES:
            raise RunnerError(
                f"Repository exceeds the {MAX_REPO_FILES} file copy limit"
            )
        for filename in files:
            item = Path(current) / filename
            if item.is_symlink():
                continue
            try:
                total_bytes += item.stat().st_size
            except OSError:
                raise RunnerError("Repository contains an unreadable file") from None
            if total_bytes > MAX_REPO_BYTES:
                raise RunnerError("Repository exceeds the 2 GiB disposable copy limit")
    shutil.copytree(source, destination, ignore=_ignore_names, symlinks=True)


def _walk_project_files(root: Path, filename: str) -> list[Path]:
    matches: list[Path] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        ignored_dirs = {item.casefold() for item in COPY_IGNORES | PRIVATE_DIRS}
        dirs[:] = [
            name
            for name in dirs
            if name.casefold() not in ignored_dirs and not _is_private_name(name)
        ]
        if filename in files:
            item = Path(current) / filename
            if not item.is_symlink():
                matches.append(item)
    return matches


def _python_projects(root: Path) -> list[Path]:
    candidates = set(_walk_project_files(root, "pyproject.toml"))
    candidates.update(_walk_project_files(root, "requirements.txt"))
    return sorted(
        candidates,
        key=lambda path: (len(path.relative_to(root).parts), path.as_posix()),
    )


def _node_projects(root: Path) -> list[Path]:
    lockfiles = _walk_project_files(root, "package-lock.json")
    return sorted(
        {path.parent for path in lockfiles},
        key=lambda path: (len(path.relative_to(root).parts), path.as_posix()),
    )


def _playwright_version(root: Path) -> str | None:
    for lockfile in _walk_project_files(root, "package-lock.json"):
        try:
            lock = json.loads(lockfile.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        packages = lock.get("packages") if isinstance(lock, dict) else None
        if isinstance(packages, dict):
            for package_name in (
                "node_modules/@playwright/test",
                "node_modules/playwright",
            ):
                entry = packages.get(package_name)
                version = entry.get("version") if isinstance(entry, dict) else None
                if isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version):
                    return version
        dependencies = lock.get("dependencies") if isinstance(lock, dict) else None
        if isinstance(dependencies, dict):
            for package_name in ("@playwright/test", "playwright"):
                entry = dependencies.get(package_name)
                version = entry.get("version") if isinstance(entry, dict) else None
                if isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version):
                    return version
    return None


def _image_for(
    profile: str, root: Path, environment: dict[str, Any] | None = None
) -> str:
    environment = environment or {}
    python_version = environment.get("python_version", "3.12")
    node_version = environment.get("node_version", "22")
    if profile == "python":
        return f"ghcr.io/astral-sh/uv:python{python_version}-bookworm-slim"
    if profile == "node":
        return f"node:{node_version}-bookworm-slim"
    if profile in {"fullstack", "playwright"}:
        version = _playwright_version(root)
        if version:
            return f"mcr.microsoft.com/playwright:v{version}-noble"
        return PLAYWRIGHT_FALLBACK_IMAGE
    raise RunnerError(f"Unsupported verification profile '{profile}'")


def _resource_limits(timeout_seconds: int) -> list[str]:
    return [
        "--cpus=2",
        "--memory=3g",
        "--memory-swap=3g",
        "--shm-size=1g",
        "--pids-limit=256",
        "--ulimit",
        "nofile=1024:1024",
        "--ulimit",
        "fsize=1073741824:1073741824",
        "--stop-timeout",
        "5",
        "--label",
        "shuttle.runner=verification",
        "--label",
        f"shuttle.timeout={timeout_seconds}",
    ]


def _docker_arguments(
    image: str,
    workspace: Path,
    command: str,
    *,
    network: str,
    timeout_seconds: int,
    working_directory: str = ".",
    environment: dict[str, str] | None = None,
    cidfile: Path | None = None,
) -> list[str]:
    relative_cwd = Path(working_directory)
    if relative_cwd.is_absolute() or ".." in relative_cwd.parts:
        raise RunnerError("Check working directory must stay inside the repository")
    cwd = "." if relative_cwd.as_posix() in {"", "."} else relative_cwd.as_posix()
    resolved_workspace = workspace.resolve(strict=True)
    resolved_cwd = (resolved_workspace / cwd).resolve(strict=False)
    current = resolved_workspace
    for part in relative_cwd.parts:
        current = current / part
        if current.is_symlink():
            raise RunnerError("Check working directory cannot contain symbolic links")
    if not resolved_cwd.is_dir() or (
        resolved_cwd != resolved_workspace
        and resolved_workspace not in resolved_cwd.parents
    ):
        raise RunnerError("Check working directory must exist inside the repository")
    project_python = (
        f"/workspace/{cwd}/.venv/bin" if cwd != "." else "/workspace/.venv/bin"
    )
    environment_args: list[str] = []
    for name, value in (environment or {}).items():
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) or "\x00" in value:
            raise RunnerError("Invalid check environment value")
        environment_args.extend(["--env", f"{name}={value}"])
    return [
        "docker",
        "run",
        "--rm",
        *(["--cidfile", str(cidfile)] if cidfile else []),
        "--network",
        network,
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=512m",
        *_resource_limits(timeout_seconds),
        "--mount",
        f"type=bind,src={workspace},dst=/workspace",
        "--workdir",
        f"/workspace/{cwd}" if cwd != "." else "/workspace",
        "--env",
        "CI=true",
        "--env",
        "HOME=/tmp",
        "--env",
        "TMPDIR=/tmp",
        "--env",
        "PIP_DISABLE_PIP_VERSION_CHECK=1",
        "--env",
        "UV_CACHE_DIR=/workspace/.shuttle-cache/uv",
        "--env",
        "UV_PYTHON_INSTALL_DIR=/workspace/.shuttle-cache/uv/python",
        "--env",
        "UV_PYTHON_DOWNLOADS=automatic",
        "--env",
        "npm_config_cache=/tmp/npm-cache",
        "--env",
        f"PATH={project_python}:/workspace/.shuttle-tools/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        *environment_args,
        "--entrypoint",
        "/bin/sh",
        image,
        "-ec",
        command,
    ]


def _run_docker(
    image: str,
    workspace: Path,
    command: str,
    *,
    network: str,
    timeout_seconds: int,
    working_directory: str = ".",
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    cidfile = workspace.parent / f"docker-{uuid.uuid4().hex}.cid"
    try:
        args = _docker_arguments(
            image,
            workspace,
            command,
            network=network,
            timeout_seconds=timeout_seconds,
            working_directory=working_directory,
            environment=environment,
            cidfile=cidfile,
        )
    except RunnerError as error:
        return {
            "status": "blocked",
            "log": str(error),
            "exit_code": None,
            "duration_seconds": round(time.monotonic() - started, 2),
        }
    try:
        result = subprocess.run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError:
        return {
            "status": "blocked",
            "log": "Docker CLI is not installed",
            "exit_code": None,
            "duration_seconds": round(time.monotonic() - started, 2),
        }
    except subprocess.TimeoutExpired as error:
        output = _decode_output(error.stdout) + _decode_output(error.stderr)
        try:
            container_id = cidfile.read_text(encoding="utf-8").strip()
        except OSError:
            container_id = ""
        if container_id:
            try:
                subprocess.run(
                    ["docker", "rm", "-f", container_id],
                    check=False,
                    capture_output=True,
                    timeout=15,
                )
            except (OSError, subprocess.TimeoutExpired):
                output += "\nDocker container cleanup could not be confirmed"
        return {
            "status": "failed",
            "log": _trim_log(output + "\nContainer command timed out"),
            "exit_code": None,
            "timed_out": True,
            "duration_seconds": round(time.monotonic() - started, 2),
        }
    except OSError:
        return {
            "status": "blocked",
            "log": "Docker could not be started",
            "exit_code": None,
            "duration_seconds": round(time.monotonic() - started, 2),
        }

    output = (result.stdout or "") + (result.stderr or "")
    try:
        cidfile.unlink(missing_ok=True)
    except OSError:
        pass
    if result.returncode == 0:
        return {
            "status": "passed",
            "log": _trim_log(output),
            "exit_code": 0,
            "duration_seconds": round(time.monotonic() - started, 2),
        }
    if result.returncode == 125:
        return {
            "status": "blocked",
            "log": _trim_log(output),
            "exit_code": result.returncode,
            "duration_seconds": round(time.monotonic() - started, 2),
        }
    return {
        "status": "failed",
        "log": _trim_log(output),
        "exit_code": result.returncode,
        "duration_seconds": round(time.monotonic() - started, 2),
    }


def _decode_output(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def _trim_log(log: str) -> str:
    log = re.sub(r"(?i)(https?://)[^\s/@:]+:[^\s/@]+@", r"\1[redacted]@", log)
    log = re.sub(
        r"(?i)(token|password|secret|authorization|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        log,
    )
    if len(log) <= MAX_LOG_CHARS:
        return log
    return "[Earlier output truncated]\n" + log[-MAX_LOG_CHARS:]


def _safe_command_summary(command: str | None) -> str | None:
    if command is None:
        return None
    command = re.sub(r"(?i)(https?://)[^\s/@:]+:[^\s/@]+@", r"\1[redacted]@", command)
    return re.sub(
        r"(?i)(token|password|secret|authorization|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        command,
    )


def _bootstrap_commands(
    root: Path,
    profile: str,
    environment: dict[str, Any],
) -> list[tuple[str, str, str]]:
    """Return image, working directory, shell command bootstrap steps."""
    steps: list[tuple[str, str, str]] = []
    use_python = profile in {"python", "fullstack", "playwright"}
    use_node = profile in {"node", "fullstack", "playwright"}
    if use_python:
        python_image = _image_for(profile, root, environment)
        for manifest in _python_projects(root):
            directory = manifest.parent.relative_to(root).as_posix() or "."
            lock_path = manifest.parent / "uv.lock"
            requirements_path = manifest.parent / "requirements.txt"
            if lock_path.exists():
                command = (
                    "mkdir -p /workspace/.shuttle-cache && "
                    f"uv python install {environment.get('python_version', '3.12')} && "
                    "uv sync --frozen --all-groups"
                )
            elif manifest.name == "pyproject.toml":
                command = (
                    "mkdir -p /workspace/.shuttle-cache && "
                    f"uv python install {environment.get('python_version', '3.12')} && uv sync --all-groups"
                )
            elif requirements_path.exists():
                command = (
                    "mkdir -p /workspace/.shuttle-cache && "
                    f"uv python install {environment.get('python_version', '3.12')} && "
                    "uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt"
                )
            else:
                continue
            if profile in {"fullstack", "playwright"}:
                command = "PATH=/workspace/.shuttle-tools/bin:$PATH " + command
            steps.append((python_image, directory, command))
    if use_node:
        node_image = _image_for(profile, root, environment)
        for directory_path in _node_projects(root):
            directory = directory_path.relative_to(root).as_posix() or "."
            steps.append(
                (node_image, directory, "npm ci --ignore-scripts --no-audit --no-fund")
            )
    return steps


def _prepare_uv_tool(workspace: Path, timeout_seconds: int) -> dict[str, Any]:
    binary_directory = workspace / ".shuttle-tools" / "bin"
    binary_directory.mkdir(parents=True, exist_ok=True)
    copy_command = (
        "mkdir -p /workspace/.shuttle-tools/bin && "
        'cp "$(command -v uv)" /workspace/.shuttle-tools/bin/uv && '
        "chmod 755 /workspace/.shuttle-tools/bin/uv"
    )
    return _run_docker(
        "ghcr.io/astral-sh/uv:python3.12-bookworm-slim",
        workspace,
        copy_command,
        network="none",
        timeout_seconds=timeout_seconds,
    )


def _artifact_files(workspace: Path) -> list[Path]:
    results: list[Path] = []
    allowed_dirs = {"playwright-report", "test-results", "screenshots", "artifacts"}
    allowed_dirs_folded = {item.casefold() for item in allowed_dirs}
    for current, dirs, files in os.walk(workspace, followlinks=False):
        ignored_dirs = {item.casefold() for item in COPY_IGNORES | PRIVATE_DIRS}
        dirs[:] = [
            name
            for name in dirs
            if name.casefold() in allowed_dirs_folded
            or name.casefold() not in ignored_dirs
            and not _is_private_name(name)
        ]
        relative_parts = Path(current).relative_to(workspace).parts
        if not any(part in allowed_dirs for part in relative_parts):
            continue
        for filename in files:
            path = Path(current) / filename
            if path.suffix.lower() in ARTIFACT_EXTENSIONS and not path.is_symlink():
                results.append(path)
                if len(results) >= MAX_ARTIFACTS:
                    return results
    return results


def _copy_artifacts(workspace: Path, artifact_directory: Any) -> list[str]:
    if not isinstance(artifact_directory, str) or not artifact_directory:
        return []
    destination = Path(artifact_directory).expanduser()
    if (
        not destination.is_absolute()
        or not destination.is_dir()
        or destination.is_symlink()
    ):
        return []
    try:
        target_root = destination.resolve(strict=True)
    except OSError:
        return []
    copied: list[str] = []
    for source in _artifact_files(workspace):
        try:
            size = source.stat().st_size
        except OSError:
            continue
        if size <= 0 or size > MAX_ARTIFACT_BYTES:
            continue
        name = re.sub(r"[^A-Za-z0-9._-]", "_", source.name)
        target = target_root / name
        suffix = 1
        while target.exists():
            target = target_root / f"{source.stem}-{suffix}{source.suffix}"
            suffix += 1
        try:
            shutil.copyfile(source, target)
            target.chmod(0o644)
        except OSError:
            continue
        copied.append(target.name)
    return copied


def _cleanup_temporary(path: str) -> None:
    def make_writable(function: Any, target: str, _error: Any) -> None:
        try:
            os.chmod(target, 0o700)
            function(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=make_writable)


def _validate_check(
    check: dict[str, Any],
) -> tuple[str, str, str, int, dict[str, str], str | None]:
    profile = check.get("profile")
    command = check.get("command")
    if profile not in PROFILES:
        raise RunnerError(
            "Check profile must be python, node, fullstack, or playwright"
        )
    if (
        not isinstance(command, str)
        or not command.strip()
        or len(command) > 4_000
        or "\x00" in command
    ):
        raise RunnerError(
            "Check command must be a non-empty string under 4,000 characters"
        )
    setup_command = check.get("setup_command")
    if setup_command is not None and (
        not isinstance(setup_command, str)
        or not setup_command.strip()
        or len(setup_command) > 4_000
        or "\x00" in setup_command
    ):
        raise RunnerError(
            "Setup command must be a non-empty string under 4,000 characters"
        )
    working_directory = check.get("working_directory", check.get("cwd", "."))
    if not isinstance(working_directory, str):
        raise RunnerError("Check working directory must be repository-relative")
    timeout_value = check.get("timeout_seconds", 300)
    try:
        timeout_seconds = max(15, min(int(timeout_value), 1_200))
    except (TypeError, ValueError):
        timeout_seconds = 300
    environment = check.get("environment", {})
    if not isinstance(environment, dict):
        raise RunnerError("Check environment must be an object")
    allowed_axes = {
        "python_version",
        "node_version",
        "browser",
        "viewport",
        "database",
        "flags",
    }
    unknown_axes = set(environment) - allowed_axes
    if unknown_axes:
        raise RunnerError(
            f"Unsupported check environment axis '{sorted(unknown_axes)[0]}'"
        )

    supports_fullstack = profile in {"fullstack", "playwright"}
    if "python_version" in environment:
        supported_python = (
            {"3.11", "3.12"}
            if profile == "python"
            else {"3.12"}
            if supports_fullstack
            else set()
        )
        if environment["python_version"] not in supported_python:
            raise RunnerError(f"Python version is unsupported for profile '{profile}'")
    if "node_version" in environment:
        supported_node = {"20", "22"} if profile == "node" else set()
        if environment["node_version"] not in supported_node:
            raise RunnerError(f"Node version is unsupported for profile '{profile}'")

    browser = environment.get(
        "browser", "chromium" if profile == "playwright" else None
    )
    if browser is not None and (
        not supports_fullstack or browser not in {"chromium", "firefox", "webkit"}
    ):
        raise RunnerError(f"Browser selection is unsupported for profile '{profile}'")
    viewport = environment.get("viewport")
    if viewport is not None and viewport not in {"desktop", "narrow"}:
        raise RunnerError("Viewport must be desktop or narrow")
    database = environment.get("database")
    if database is not None and database not in {"sqlite", "postgres"}:
        raise RunnerError("Database must be sqlite or postgres")

    container_environment: dict[str, str] = {"SHUTTLE_PROFILE": profile}
    if browser:
        container_environment["SHUTTLE_BROWSER"] = browser
        container_environment["PLAYWRIGHT_BROWSERS_PATH"] = "/ms-playwright"
    if not viewport and browser:
        viewport = "desktop"
    if viewport:
        container_environment["SHUTTLE_VIEWPORT"] = viewport
    if database == "sqlite":
        container_environment["SHUTTLE_DATABASE_URL"] = (
            "sqlite:////workspace/.shuttle-cache/test.sqlite"
        )
        container_environment["DATABASE_URL"] = container_environment[
            "SHUTTLE_DATABASE_URL"
        ]
    flags = environment.get("flags", {})
    if not isinstance(flags, dict):
        raise RunnerError("Feature flags must be an object of non-secret values")
    secret_markers = (
        "SECRET",
        "TOKEN",
        "PASSWORD",
        "CREDENTIAL",
        "API_KEY",
        "AUTH",
        "PRIVATE",
        "URL",
    )
    for key, value in flags.items():
        if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]{0,63}", key
        ):
            raise RunnerError("Feature flag names must be simple identifiers")
        normalized_key = key.upper()
        if any(marker in normalized_key for marker in secret_markers):
            raise RunnerError(
                "Credential-like values cannot be passed as feature flags"
            )
        if (
            not isinstance(value, (str, int, float, bool))
            or len(str(value)) > 256
            or "\x00" in str(value)
        ):
            raise RunnerError("Feature flag values must be short scalar values")
        container_environment[f"SHUTTLE_FLAG_{normalized_key}"] = (
            str(value).lower() if isinstance(value, bool) else str(value)
        )

    return (
        profile,
        command,
        working_directory,
        timeout_seconds,
        container_environment,
        setup_command,
    )


def _start_postgres() -> tuple[str | None, str | None, str | None]:
    network = f"shuttle-internal-{uuid.uuid4().hex[:12]}"
    container = f"shuttle-postgres-{uuid.uuid4().hex[:12]}"
    try:
        network_result = subprocess.run(
            ["docker", "network", "create", "--internal", network],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, None, "Docker could not create the internal database network"
    if network_result.returncode != 0:
        return None, None, "Docker could not create the internal database network"
    try:
        database_result = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                container,
                "--network",
                network,
                "--network-alias",
                "postgres",
                "--cpus=0.5",
                "--memory=512m",
                "--memory-swap=512m",
                "--pids-limit=100",
                "--read-only",
                "--tmpfs",
                "/var/lib/postgresql/data:rw,nosuid,nodev,size=512m",
                "--tmpfs",
                "/var/run/postgresql:rw,nosuid,nodev,size=16m,mode=1777",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=16m,mode=1777",
                "--env",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "--env",
                "POSTGRES_DB=shuttle",
                "postgres:16-alpine",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=45,
        )
    except (OSError, subprocess.TimeoutExpired):
        _remove_postgres(network, container)
        return None, None, "Docker could not start the internal database service"
    if database_result.returncode != 0:
        _remove_postgres(network, container)
        return None, None, "Docker could not start the internal database service"

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            ready = subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "pg_isready",
                    "-U",
                    "postgres",
                    "-d",
                    "shuttle",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=4,
            )
        except (OSError, subprocess.TimeoutExpired):
            time.sleep(0.4)
            continue
        if ready.returncode == 0:
            return network, container, None
        time.sleep(0.4)
    _remove_postgres(network, container)
    return None, None, "Internal database service did not become ready"


def _remove_postgres(network: str | None, container: str | None) -> None:
    for arguments in (
        ["docker", "rm", "-f", container] if container else None,
        ["docker", "network", "rm", network] if network else None,
    ):
        if arguments:
            try:
                subprocess.run(arguments, capture_output=True, check=False, timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                continue


def _verify_sync(root: Path, check: dict[str, Any]) -> dict[str, Any]:
    try:
        repository = _safe_root(root)
        (
            profile,
            command,
            working_directory,
            timeout_seconds,
            container_environment,
            setup_command,
        ) = _validate_check(check)
    except (OSError, RunnerError) as error:
        return {"status": "blocked", "log": str(error), "artifacts": []}

    docker_ok, docker_message = _docker_version()
    if not docker_ok:
        return {
            "status": "blocked",
            "log": docker_message,
            "command": _safe_command_summary(check.get("command")),
            "profile": check.get("profile"),
            "exit_code": None,
            "artifacts": [],
        }

    temporary = tempfile.mkdtemp(prefix="shuttle-verify-")
    workspace = Path(temporary) / "workspace"
    started = time.monotonic()
    try:
        try:
            _copy_repository(repository, workspace)
        except (OSError, RunnerError) as error:
            return {"status": "blocked", "log": str(error), "artifacts": []}

        environment_axes = check.get("environment", {})
        image = _image_for(profile, workspace, environment_axes)
        bootstrap_logs: list[str] = []
        if profile in {"fullstack", "playwright"}:
            remaining = timeout_seconds - int(time.monotonic() - started)
            if remaining < 15:
                return {
                    "status": "blocked",
                    "log": "Dependency bootstrap exceeded the check time budget",
                    "command": _safe_command_summary(command),
                    "profile": profile,
                    "exit_code": None,
                    "artifacts": [],
                }
            uv_result = _prepare_uv_tool(workspace, remaining)
            bootstrap_logs.append(uv_result["log"])
            if uv_result["status"] != "passed":
                return {
                    "status": "blocked",
                    "log": _trim_log(
                        f"Could not prepare isolated Python tooling\n{uv_result['log']}"
                    ),
                    "bootstrap_log": _trim_log("\n".join(bootstrap_logs)),
                    "command": _safe_command_summary(command),
                    "profile": profile,
                    "exit_code": uv_result.get("exit_code"),
                    "artifacts": [],
                }
        bootstrap_steps = (
            [(image, working_directory, setup_command)]
            if setup_command
            else _bootstrap_commands(workspace, profile, environment_axes)
        )
        for bootstrap_image, directory, bootstrap_command in bootstrap_steps:
            remaining = timeout_seconds - int(time.monotonic() - started)
            if remaining < 15:
                return {
                    "status": "blocked",
                    "log": "Dependency bootstrap exceeded the check time budget",
                    "bootstrap_log": _trim_log("\n".join(bootstrap_logs)),
                    "command": _safe_command_summary(command),
                    "setup_command": _safe_command_summary(setup_command),
                    "profile": profile,
                    "exit_code": None,
                    "artifacts": [],
                }
            result = _run_docker(
                bootstrap_image,
                workspace,
                bootstrap_command,
                network="bridge",
                timeout_seconds=remaining,
                working_directory=directory,
            )
            bootstrap_logs.append(result["log"])
            if result["status"] != "passed":
                return {
                    "status": "blocked",
                    "log": _trim_log(f"Dependency bootstrap failed\n{result['log']}"),
                    "bootstrap_log": _trim_log("\n".join(bootstrap_logs)),
                    "command": _safe_command_summary(command),
                    "setup_command": _safe_command_summary(setup_command),
                    "profile": profile,
                    "exit_code": result.get("exit_code"),
                    "artifacts": [],
                }

        remaining = timeout_seconds - int(time.monotonic() - started)
        if remaining < 1:
            return {
                "status": "blocked",
                "log": "Dependency bootstrap exceeded the check time budget",
                "bootstrap_log": _trim_log("\n".join(bootstrap_logs)),
                "command": _safe_command_summary(command),
                "setup_command": _safe_command_summary(setup_command),
                "profile": profile,
                "exit_code": None,
                "artifacts": [],
            }
        (workspace / ".shuttle-cache").mkdir(exist_ok=True)
        database_network = None
        database_container = None
        test_network = "none"
        if environment_axes.get("database") == "postgres":
            database_network, database_container, database_error = _start_postgres()
            if database_error:
                return {
                    "status": "blocked",
                    "log": database_error,
                    "bootstrap_log": _trim_log("\n".join(bootstrap_logs)),
                    "command": _safe_command_summary(command),
                    "setup_command": _safe_command_summary(setup_command),
                    "profile": profile,
                    "exit_code": None,
                    "artifacts": [],
                }
            test_network = database_network or "none"
            postgres_url = "postgresql://postgres@postgres:5432/shuttle"
            container_environment["SHUTTLE_DATABASE_URL"] = postgres_url
            container_environment["DATABASE_URL"] = postgres_url
        try:
            result = _run_docker(
                image,
                workspace,
                command,
                network=test_network,
                timeout_seconds=remaining,
                working_directory=working_directory,
                environment=container_environment,
            )
        finally:
            if database_container or database_network:
                _remove_postgres(database_network, database_container)
        artifacts = _copy_artifacts(workspace, check.get("_artifacts_dir"))
        result["artifacts"] = artifacts
        result["name"] = check.get("name")
        result["profile"] = profile
        result["strategy"] = check.get("strategy")
        result["command"] = _safe_command_summary(command)
        result["setup_command"] = _safe_command_summary(setup_command)
        result["runtime"] = {
            "image": image,
            "working_directory": working_directory,
            "network": test_network,
            "python_version": environment_axes.get(
                "python_version",
                "3.12" if profile in {"fullstack", "playwright"} else None,
            ),
            "node_version": environment_axes.get("node_version"),
            "browser": environment_axes.get(
                "browser", "chromium" if profile == "playwright" else None
            ),
            "viewport": environment_axes.get(
                "viewport",
                "desktop"
                if profile == "playwright" or environment_axes.get("browser")
                else None,
            ),
            "database": environment_axes.get("database"),
            "flags": environment_axes.get("flags", {}),
        }
        result["duration_seconds"] = round(time.monotonic() - started, 2)
        if bootstrap_logs:
            result["bootstrap_log"] = _trim_log("\n".join(bootstrap_logs))
        return result
    finally:
        _cleanup_temporary(temporary)


async def verify(root: Path, check: dict[str, Any]) -> dict[str, Any]:
    """Run a check on a disposable copy, bootstrapping dependencies separately."""
    return await asyncio.to_thread(_verify_sync, Path(root), check)


__all__ = ["RunnerError", "PROFILES", "diagnostics", "verify"]
