from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shuttle.repository import (
    RepositoryError,
    StaleBase,
    _git_auth_env,
    _github_parts,
    _run_git,
    import_repo,
    publish,
    publish_draft_pr,
)


class RepositoryTests(unittest.TestCase):
    def test_accepts_only_plain_github_https_repo_urls(self):
        self.assertEqual(
            _github_parts("https://github.com/octo/project.git"),
            ("octo", "project", "https://github.com/octo/project.git"),
        )
        for url in (
            "git@github.com:octo/project.git",
            "http://github.com/octo/project",
            "https://github.com.evil.test/octo/project",
            "https://user:pass@github.com/octo/project",
        ):
            with self.subTest(url=url), self.assertRaises(RepositoryError):
                _github_parts(url)

    def test_import_requires_a_new_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "existing"
            destination.mkdir()
            with self.assertRaises(RepositoryError):
                import_repo("https://github.com/octo/project", "", destination)

    def test_import_rejects_option_like_branch_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(RepositoryError):
                import_repo(
                    "https://github.com/octo/project",
                    "--upload-pack=evil",
                    Path(temporary) / "checkout",
                )

    def test_import_uses_staging_then_returns_snapshot_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "checkout"

            def fake_run(args, cwd, env):
                if "clone" in args:
                    Path(args[-1], ".git").mkdir()
                    return ""
                if args[0] == "symbolic-ref":
                    return "origin/main"
                if args[0] == "check-ref-format":
                    return ""
                if args[0] == "rev-parse":
                    return "a" * 40
                return ""

            with (
                patch("shuttle.repository._keychain_credential", return_value=None),
                patch("shuttle.repository._run_git", side_effect=fake_run),
            ):
                result = import_repo(
                    "https://github.com/octo/project", "main", destination
                )
            self.assertEqual(result["branch"], "main")
            self.assertEqual(result["commit"], "a" * 40)
            self.assertTrue((destination / ".git").is_dir())

    def test_publish_recovers_partial_push_and_never_forces(self):
        candidate = "a" * 40
        base_commit = "b" * 40
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            push_calls = []
            ls_remote_count = 0

            def fake_git(args, cwd, env):
                nonlocal ls_remote_count
                if args[:2] == ["rev-parse", "--show-toplevel"]:
                    return str(root)
                if args[:2] == ["rev-parse", "--verify"]:
                    return candidate
                if args[0] == "ls-remote":
                    ls_remote_count += 1
                    if ls_remote_count == 1:
                        return ""
                    return f"{candidate}\t{args[-1]}"
                if args[0] == "push":
                    push_calls.append(args)
                    raise RepositoryError(
                        "simulated lost response after successful push"
                    )
                raise AssertionError(args)

            with (
                patch(
                    "shuttle.repository._keychain_credential",
                    return_value=("octo", "secret"),
                ),
                patch("shuttle.repository._run_git", side_effect=fake_git),
                patch(
                    "shuttle.repository._github_api",
                    return_value={"commit": {"sha": base_commit}},
                ),
                patch(
                    "shuttle.repository.publish_draft_pr",
                    return_value={
                        "created": True,
                        "pull_request": {
                            "html_url": "https://github.com/octo/project/pull/1"
                        },
                    },
                ),
            ):
                result = publish(
                    root,
                    "https://github.com/octo/project",
                    "main",
                    base_commit,
                    "task 7",
                    "Title",
                    "Body",
                    candidate,
                )

        self.assertEqual(result["url"], "https://github.com/octo/project/pull/1")
        self.assertTrue(result["branch"].startswith("shuttle/task-7/"))
        self.assertEqual(len(push_calls), 1)
        self.assertNotIn("--force", push_calls[0])
        self.assertNotIn("-f", push_calls[0])

    def test_publish_detects_stale_base_before_push(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch(
                    "shuttle.repository._keychain_credential",
                    return_value=("octo", "secret"),
                ),
                patch("shuttle.repository._run_git", side_effect=[str(root), "a" * 40]),
                patch(
                    "shuttle.repository._github_api",
                    return_value={"commit": {"sha": "c" * 40}},
                ),
                patch("shuttle.repository._git_auth_env", return_value={}),
                patch("shuttle.repository.publish_draft_pr") as create_pr,
            ):
                with self.assertRaises(StaleBase):
                    publish(
                        root,
                        "https://github.com/octo/project",
                        "main",
                        "b" * 40,
                        "task",
                        "Title",
                        "Body",
                        "a" * 40,
                    )
            create_pr.assert_not_called()

    def test_git_errors_redact_keychain_password_and_basic_header(self):
        environment = _git_auth_env(("octo", "sensitive-token"))
        header = environment["GIT_CONFIG_VALUE_0"]
        with patch(
            "shuttle.repository.subprocess.run",
            return_value=type(
                "Result",
                (),
                {
                    "returncode": 1,
                    "stdout": "",
                    "stderr": f"failed Authorization Basic {header.split('Basic ', 1)[1]} sensitive-token",
                },
            )(),
        ):
            with self.assertRaises(RepositoryError) as raised:
                _run_git(["push"], Path("."), environment)
        self.assertNotIn("sensitive-token", str(raised.exception))
        self.assertNotIn(header, str(raised.exception))

    def test_draft_pr_creation_is_idempotent_after_a_partial_422_response(self):
        existing = {"number": 17, "html_url": "https://github.com/octo/project/pull/17"}
        with patch(
            "shuttle.repository._github_api",
            side_effect=[
                {},
                [],
                RepositoryError("GitHub API returned HTTP 422: already exists"),
                [existing],
            ],
        ) as api:
            result = publish_draft_pr(
                "octo",
                "project",
                "shuttle/task/candidate",
                "main",
                "Title",
                "Body",
                "token",
            )
        self.assertFalse(result["created"])
        self.assertEqual(result["pull_request"], existing)
        post_call = api.call_args_list[2]
        self.assertEqual(post_call.args[2], "POST")
        self.assertTrue(post_call.args[3]["draft"])

    def test_draft_pr_raises_stale_base_before_creating_a_request(self):
        with patch(
            "shuttle.repository._github_api",
            side_effect=[{}, {"commit": {"sha": "c" * 40}}],
        ) as api:
            with self.assertRaises(StaleBase):
                publish_draft_pr(
                    "octo",
                    "project",
                    "shuttle/task/candidate",
                    "main",
                    "Title",
                    "Body",
                    "token",
                    "b" * 40,
                )
        self.assertEqual(api.call_count, 2)


if __name__ == "__main__":
    unittest.main()
