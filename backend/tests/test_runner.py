from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shuttle import runner


class RunnerPolicyTests(unittest.TestCase):
    def test_profile_validation_rejects_unsupported_environment_combinations(
        self,
    ) -> None:
        with self.assertRaisesRegex(
            runner.RunnerError, "Python version is unsupported"
        ):
            runner._validate_check(
                {
                    "profile": "node",
                    "command": "npm test",
                    "environment": {"python_version": "3.12"},
                }
            )
        with self.assertRaisesRegex(
            runner.RunnerError, "Browser selection is unsupported"
        ):
            runner._validate_check(
                {
                    "profile": "python",
                    "command": "pytest",
                    "environment": {"browser": "chromium"},
                }
            )

    def test_check_environment_maps_only_non_secret_feature_flags(self) -> None:
        parsed = runner._validate_check(
            {
                "profile": "playwright",
                "command": "npx --no-install playwright test",
                "environment": {
                    "python_version": "3.12",
                    "browser": "webkit",
                    "viewport": "narrow",
                    "database": "sqlite",
                    "flags": {"new_checkout": True, "region": "test"},
                },
            }
        )
        self.assertEqual(parsed[0], "playwright")
        self.assertEqual(parsed[4]["SHUTTLE_BROWSER"], "webkit")
        self.assertEqual(parsed[4]["SHUTTLE_VIEWPORT"], "narrow")
        self.assertEqual(parsed[4]["SHUTTLE_FLAG_NEW_CHECKOUT"], "true")
        self.assertEqual(parsed[4]["DATABASE_URL"], parsed[4]["SHUTTLE_DATABASE_URL"])

        with self.assertRaisesRegex(runner.RunnerError, "Credential-like"):
            runner._validate_check(
                {
                    "profile": "node",
                    "command": "npm test",
                    "environment": {"flags": {"api_key": "x"}},
                }
            )
        with self.assertRaisesRegex(runner.RunnerError, "Node version is unsupported"):
            runner._validate_check(
                {
                    "profile": "playwright",
                    "command": "npm test",
                    "environment": {"node_version": "22"},
                }
            )

    def test_image_selection_tracks_python_node_and_playwright_versions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frontend = root / "web"
            frontend.mkdir()
            (frontend / "package-lock.json").write_text(
                json.dumps(
                    {
                        "packages": {
                            "node_modules/@playwright/test": {"version": "1.55.0"}
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                runner._image_for("python", root, {"python_version": "3.11"}),
                "ghcr.io/astral-sh/uv:python3.11-bookworm-slim",
            )
            self.assertEqual(
                runner._image_for("node", root, {"node_version": "20"}),
                "node:20-bookworm-slim",
            )
            self.assertEqual(
                runner._image_for("playwright", root),
                "mcr.microsoft.com/playwright:v1.55.0-noble",
            )

    def test_docker_arguments_mount_only_the_disposable_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "web").mkdir()
            arguments = runner._docker_arguments(
                "node:22-bookworm-slim",
                root,
                "npm test",
                network="none",
                timeout_seconds=60,
                working_directory="web",
                environment={"SHUTTLE_BROWSER": "chromium"},
            )
        rendered = " ".join(arguments)
        self.assertIn("--network none", rendered)
        self.assertIn(f"src={root},dst=/workspace", rendered)
        self.assertIn("/workspace/web", rendered)
        self.assertIn("SHUTTLE_BROWSER=chromium", rendered)
        self.assertNotIn("/Users/typ/.claude", rendered)

    def test_copy_excludes_local_credentials_and_build_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            source = parent / "source"
            destination = parent / "copy"
            source.mkdir()
            (source / "app.py").write_text("app", encoding="utf-8")
            (source / ".env.local").write_text("must-not-copy", encoding="utf-8")
            (source / ".git").mkdir()
            (source / ".git" / "config").write_text("git config", encoding="utf-8")
            (source / "node_modules").mkdir()
            (source / "node_modules" / "package.json").write_text(
                "{}", encoding="utf-8"
            )

            runner._copy_repository(source, destination)

            self.assertTrue((source / ".env.local").exists())
            self.assertTrue((destination / "app.py").exists())
            self.assertFalse((destination / ".env.local").exists())
            self.assertFalse((destination / ".git").exists())
            self.assertFalse((destination / "node_modules").exists())


class VerifyTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_bootstraps_then_runs_offline_on_a_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            root = parent / "repo"
            root.mkdir()
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8"
            )
            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            web = root / "web"
            web.mkdir()
            (web / "package.json").write_text("{}", encoding="utf-8")
            (web / "package-lock.json").write_text("{}", encoding="utf-8")
            artifacts = parent / "artifacts"
            artifacts.mkdir()
            seen = []

            def fake_docker(
                image,
                workspace,
                command,
                *,
                network,
                timeout_seconds,
                working_directory=".",
                environment=None,
            ):
                seen.append((image, network, working_directory, environment or {}))
                self.assertNotEqual(Path(workspace), root)
                if network == "none":
                    results = Path(workspace) / "web" / "test-results"
                    results.mkdir(exist_ok=True)
                    (results / "browser.png").write_bytes(b"image-data")
                return {
                    "status": "passed",
                    "log": "ok",
                    "exit_code": 0,
                    "duration_seconds": 0.01,
                }

            with (
                patch.object(runner, "_docker_version", return_value=(True, "test")),
                patch.object(runner, "_run_docker", side_effect=fake_docker),
            ):
                result = await runner.verify(
                    root,
                    {
                        "profile": "fullstack",
                        "command": "python -m pytest",
                        "working_directory": ".",
                        "timeout_seconds": 120,
                        "environment": {"database": "sqlite", "viewport": "desktop"},
                        "_artifacts_dir": str(artifacts),
                    },
                )

            self.assertEqual(result["status"], "passed")
            self.assertIn("browser.png", result["artifacts"])
            self.assertTrue((artifacts / "browser.png").exists())
            self.assertFalse((root / ".venv").exists())
            self.assertGreaterEqual(len(seen), 3)
            self.assertEqual(seen[0][1], "none")
            self.assertTrue(all(network == "bridge" for _, network, _, _ in seen[1:-1]))
            self.assertEqual(seen[-1][1], "none")
            self.assertEqual(result["exit_code"], 0)
            self.assertEqual(result["runtime"]["database"], "sqlite")

    async def test_custom_setup_runs_in_network_phase_and_replaces_auto_bootstrap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8"
            )
            (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            seen = []

            def fake_docker(
                image,
                workspace,
                command,
                *,
                network,
                timeout_seconds,
                working_directory=".",
                environment=None,
            ):
                seen.append((command, network))
                return {"status": "passed", "log": "ok", "exit_code": 0}

            with (
                patch.object(runner, "_docker_version", return_value=(True, "test")),
                patch.object(runner, "_run_docker", side_effect=fake_docker),
            ):
                result = await runner.verify(
                    root,
                    {
                        "profile": "python",
                        "command": "python -m pytest",
                        "setup_command": "uv sync --frozen --no-dev",
                        "timeout_seconds": 120,
                    },
                )

            self.assertEqual(result["status"], "passed")
            self.assertEqual(
                seen,
                [("uv sync --frozen --no-dev", "bridge"), ("python -m pytest", "none")],
            )
            self.assertEqual(result["setup_command"], "uv sync --frozen --no-dev")

    async def test_verify_returns_blocked_for_unsupported_profile(self) -> None:
        result = await runner.verify(Path("."), {"profile": "shell", "command": "id"})
        self.assertEqual(result["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
