"""Safe GitHub repository import and draft pull request helpers.

All Git invocations use argument arrays, a clean environment, and a temporary
checkout. Repository configuration and hooks are not enabled during import.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


GITHUB_API = "https://api.github.com"
_REPO_PATH = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")


class RepositoryError(RuntimeError):
    """An import or GitHub API operation could not be completed safely."""


class StaleBase(RepositoryError):
    """The target branch no longer matches the base approved for this task."""


def _open_url(request: urllib.request.Request, timeout: int) -> Any:
    """Use platform trust roots through truststore when the dependency exists."""
    try:
        import truststore

        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        context = ssl.create_default_context()
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def _network_error(exc: BaseException) -> str:
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "GitHub DNS lookup failed"
    if isinstance(reason, (ssl.SSLError, ssl.CertificateError)):
        return "GitHub TLS certificate validation failed"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "GitHub request timed out"
    return "GitHub network request failed"


def _github_parts(url: str) -> tuple[str, str, str]:
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise RepositoryError("仓库地址格式有误，请使用 https://github.com/所有者/仓库名") from exc
    if parsed.scheme != "https" or parsed.hostname not in {
        "github.com",
        "www.github.com",
    }:
        raise RepositoryError("请使用 GitHub 仓库的 HTTPS 地址，例如 https://github.com/owner/repo")
    if parsed.username or parsed.password or port is not None:
        raise RepositoryError(
            "仓库地址不能包含账号、密码或自定义端口。"
        )
    match = _REPO_PATH.fullmatch(parsed.path)
    if not match or match.group(1) in {".", ".."} or match.group(2) in {".", ".."}:
        raise RepositoryError(
            "请粘贴仓库首页地址，例如 https://github.com/owner/repo"
        )
    return (
        match.group(1),
        match.group(2),
        f"https://github.com/{match.group(1)}/{match.group(2)}.git",
    )


def _clean_git_env() -> dict[str, str]:
    allowed = {"PATH", "HOME", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT"}
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
        }
    )
    return env


def _keychain_credential() -> tuple[str, str] | None:
    """Read a github.com credential through Apple's standard Git helper."""
    if (
        not shutil.which("git")
        or os.name != "posix"
        or not Path("/System/Library/Keychains").exists()
    ):
        return None
    try:
        result = subprocess.run(
            ["git", "credential-osxkeychain", "get"],
            input="protocol=https\nhost=github.com\n\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=5,
            cwd=tempfile.gettempdir(),
            env=_clean_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    fields = dict(
        line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
    )
    username, password = fields.get("username"), fields.get("password")
    return (username, password) if username and password else None


def _git_auth_env(credential: tuple[str, str] | None) -> dict[str, str]:
    env = _clean_git_env()
    if credential:
        raw = f"{credential[0]}:{credential[1]}".encode()
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = (
            f"Authorization: Basic {base64.b64encode(raw).decode()}"
        )
    return env


def _validated_branch_name(branch: str, cwd: Path) -> str:
    actual_branch = branch.removeprefix("refs/remotes/origin/")
    if actual_branch.startswith("-") or "\\" in actual_branch:
        raise RepositoryError("Invalid branch name")
    _run_git(["check-ref-format", "--branch", actual_branch], cwd, _clean_git_env())
    return actual_branch


def _run_git(args: list[str], cwd: Path | None, env: dict[str, str]) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepositoryError(f"Git command failed: {type(exc).__name__}") from exc
    if result.returncode:
        # Git may echo remote URLs or server diagnostics. Never return credentials.
        detail = result.stderr[-2000:].replace("\r", " ")
        configured_header = env.get("GIT_CONFIG_VALUE_0", "")
        if configured_header.startswith("Authorization: Basic "):
            encoded = configured_header.removeprefix("Authorization: Basic ")
            try:
                decoded = base64.b64decode(encoded).decode()
                username, password = decoded.split(":", 1)
            except (ValueError, UnicodeError):
                username, password = "", ""
            for secret in (configured_header, encoded, password):
                if secret:
                    detail = detail.replace(secret, "[REDACTED]")
        raise RepositoryError(f"Git command failed ({result.returncode}): {detail}")
    return result.stdout.strip()


def import_repo(url: str, branch: str, destination: Path) -> dict[str, Any]:
    """Import a GitHub HTTPS repository into a new destination atomically.

    The destination must not exist. Clone and checkout run with system/global
    Git configuration disabled. No submodules, filters, hooks, or LFS actions
    are invoked. The returned commit is the immutable imported snapshot ID.
    """
    _owner, _repo, clone_url = _github_parts(url)
    destination = Path(destination).expanduser()
    if destination.exists() or destination.is_symlink():
        raise RepositoryError("Destination must not already exist")
    parent = destination.parent.resolve(strict=True)
    if not parent.is_dir():
        raise RepositoryError("Destination parent must be a directory")
    requested_branch = branch
    if requested_branch:
        _validated_branch_name(requested_branch, parent)

    staging = Path(tempfile.mkdtemp(prefix=".repo-import-", dir=parent))
    # Clone into the already-created empty staging folder.
    auth_env = _git_auth_env(_keychain_credential())
    try:
        clone_args = [
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.autocrlf=false",
            "clone",
            "--no-checkout",
            "--",
            clone_url,
            str(staging),
        ]
        _run_git(clone_args, None, auth_env)
        checkout_env = _clean_git_env()
        if requested_branch.startswith("refs/remotes/origin/"):
            actual_branch = _validated_branch_name(requested_branch, staging)
        else:
            actual_branch = requested_branch
        if not actual_branch:
            remote_head = _run_git(
                ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                staging,
                checkout_env,
            )
            if not remote_head.startswith("origin/"):
                raise RepositoryError(
                    "GitHub clone did not provide a default branch reference"
                )
            actual_branch = remote_head.removeprefix("origin/")
        _validated_branch_name(actual_branch, staging)
        _run_git(
            [
                "-c",
                "core.hooksPath=/dev/null",
                "checkout",
                "--detach",
                f"refs/remotes/origin/{actual_branch}",
            ],
            staging,
            checkout_env,
        )
        commit = _run_git(["rev-parse", "HEAD"], staging, checkout_env)
        (staging / ".git").resolve(strict=True)
        os.replace(staging, destination)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {
        "url": clone_url.removesuffix(".git"),
        "branch": actual_branch,
        "commit": commit,
        "path": str(destination),
    }


def publish_draft_pr(
    owner: str,
    repo: str,
    head: str,
    base: str,
    title: str,
    body: str,
    token: str,
    expected_base_sha: str | None = None,
) -> dict[str, Any]:
    """Create or find an open draft PR using GitHub REST, without pushing refs.

    Repeated calls are idempotent for an existing open PR. If expected_base_sha
    is supplied, a changed target branch is rejected before PR creation.
    """
    if not all(
        re.fullmatch(r"[A-Za-z0-9_.-]+", value or "") and value not in {".", ".."}
        for value in (owner, repo)
    ):
        raise RepositoryError("Invalid GitHub owner or repository")
    if not head or not base or not token:
        raise RepositoryError("head, base, and token are required")
    api_repo = f"{GITHUB_API}/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repo, safe='')}"
    repo_info = _github_api(api_repo, token)
    if expected_base_sha:
        branch_info = _github_api(
            f"{api_repo}/branches/{urllib.parse.quote(base, safe='')}", token
        )
        if (
            branch_info.get("commit", {}).get("sha", "").lower()
            != expected_base_sha.lower()
        ):
            raise StaleBase("Base branch changed since the task was planned")
    query = urllib.parse.urlencode(
        {"state": "open", "head": f"{owner}:{head}", "base": base}
    )
    existing = _github_api(f"{api_repo}/pulls?{query}", token)
    if existing:
        return {"created": False, "pull_request": existing[0]}
    payload = {"title": title, "body": body, "head": head, "base": base, "draft": True}
    try:
        pr = _github_api(f"{api_repo}/pulls", token, "POST", payload)
    except RepositoryError as exc:
        # A concurrent retry can race the initial lookup and receive 422.
        if "HTTP 422" not in str(exc):
            raise
        existing = _github_api(f"{api_repo}/pulls?{query}", token)
        if not existing:
            raise
        return {"created": False, "pull_request": existing[0]}
    return {"created": True, "pull_request": pr}


def github_diagnostics() -> dict[str, Any]:
    """Report whether a usable GitHub Keychain credential is available."""
    credential = _keychain_credential()
    if not credential:
        return {
            "ok": False,
            "message": "No GitHub credential found in macOS Git Keychain helper",
        }
    try:
        _github_api("https://api.github.com/user", credential[1])
    except RepositoryError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "message": "GitHub Keychain credential is valid"}


def _github_api(
    url: str, token: str, method: str = "GET", payload: dict[str, Any] | None = None
) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open_url(request, timeout=20) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get("message", "")
        except (ValueError, AttributeError):
            detail = ""
        if exc.code == 401:
            message = "GitHub rejected the credential"
        elif exc.code == 403:
            message = f"GitHub denied the operation: {detail or 'check token permissions or API rate limit'}"
        else:
            message = f"GitHub API returned HTTP {exc.code}: {detail}"
        raise RepositoryError(message) from exc
    except (urllib.error.URLError, TimeoutError, socket.gaierror, ssl.SSLError) as exc:
        raise RepositoryError(_network_error(exc)) from exc


def publish(
    root: Path,
    url: str,
    base: str,
    base_commit: str,
    task_id: str,
    title: str,
    body: str,
    candidate: str,
) -> dict[str, Any]:
    """Push one exact candidate commit to a unique branch and open a draft PR.

    The push is create-only. If a retry finds the task branch already pointing
    at the same commit it continues idempotently. Existing divergent refs are
    never overwritten. A changed base raises :class:`StaleBase`.
    """
    owner, repo, remote_url = _github_parts(url)
    root = Path(root).resolve(strict=True)
    env = _clean_git_env()
    inside = _run_git(["rev-parse", "--show-toplevel"], root, env)
    if Path(inside).resolve() != root:
        raise RepositoryError("root must be the repository root")
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", candidate):
        raise RepositoryError("candidate must be a full commit ID")
    candidate_sha = _run_git(
        ["rev-parse", "--verify", f"{candidate}^{{commit}}"], root, env
    )
    if candidate_sha.lower() != candidate.lower():
        raise RepositoryError("candidate does not resolve to the requested commit")
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", base_commit):
        raise RepositoryError("base_commit must be a full commit ID")
    candidate_sha = candidate_sha.lower()
    base_commit = base_commit.lower()

    credential = _keychain_credential()
    if not credential:
        raise RepositoryError("No GitHub Keychain credential is available")
    token = credential[1]
    api_repo = f"{GITHUB_API}/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repo, safe='')}"
    branch_info = _github_api(
        f"{api_repo}/branches/{urllib.parse.quote(base, safe='')}", token
    )
    remote_base = branch_info.get("commit", {}).get("sha")
    if remote_base != base_commit:
        raise StaleBase(f"Base branch moved from {base_commit} to {remote_base}")

    task_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", task_id).strip("-.")[:48] or "task"
    head_branch = f"shuttle/{task_slug}/{candidate_sha}"
    ref = f"refs/heads/{head_branch}"
    auth_env = _git_auth_env(credential)
    remote_lines = _run_git(
        ["ls-remote", "--heads", "--", remote_url, ref], root, auth_env
    ).splitlines()
    current_remote_sha = remote_lines[0].split()[0] if remote_lines else None
    if current_remote_sha and current_remote_sha != candidate_sha:
        raise RepositoryError(
            "Task branch already exists at a different commit; refusing to overwrite"
        )

    if not current_remote_sha:
        try:
            _run_git(
                ["push", "--", remote_url, f"{candidate_sha}:{ref}"], root, auth_env
            )
        except RepositoryError:
            # The push may have reached GitHub before the connection failed.
            # A retry is safe only when GitHub confirms the exact same commit.
            after_lines = _run_git(
                ["ls-remote", "--heads", "--", remote_url, ref], root, auth_env
            ).splitlines()
            after_sha = after_lines[0].split()[0] if after_lines else None
            if after_sha != candidate_sha:
                raise

    # Check the approved base again after push to detect a race. An orphaned
    # immutable task branch is safe and a later retry can reuse it.
    branch_info = _github_api(
        f"{api_repo}/branches/{urllib.parse.quote(base, safe='')}", token
    )
    remote_base = branch_info.get("commit", {}).get("sha")
    if remote_base != base_commit:
        raise StaleBase(
            f"Base branch moved from {base_commit} to {remote_base} after publishing the task branch"
        )
    pr_result = publish_draft_pr(
        owner,
        repo,
        head_branch,
        base,
        title,
        body,
        token,
        expected_base_sha=base_commit,
    )
    pr = pr_result["pull_request"]
    return {
        "url": pr.get("html_url"),
        "branch": head_branch,
        "candidate": candidate_sha,
        "base": base,
        "base_commit": base_commit,
        "created": pr_result["created"],
        "pull_request": pr,
    }
