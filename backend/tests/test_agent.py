from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from shuttle import agent


class AgentScopeTests(unittest.TestCase):
    def test_scope_prefixes_are_exact_and_root_requires_explicit_approval(self) -> None:
        prefixes = agent._normalise_prefixes(
            ["backend", "frontend/src", "../outside", "src/*", "."]
        )
        self.assertEqual(prefixes, ("backend", "frontend/src"))
        self.assertEqual(agent._normalise_prefixes(["."], allow_root=True), (".",))

    def test_scope_checks_child_paths_without_prefix_collisions(self) -> None:
        self.assertTrue(agent._within_scope("backend/api.py", ("backend",)))
        self.assertFalse(agent._within_scope("backend-old/api.py", ("backend",)))

    def test_repo_paths_reject_traversal_symlinks_and_private_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "safe").mkdir()
            (root / ".env.local").write_text("not-read", encoding="utf-8")
            (root / "outside").mkdir()
            (root / "safe" / "linked").symlink_to(
                root / "outside", target_is_directory=True
            )

            self.assertEqual(agent._repo_path(root, ".", (".",)), root.resolve())
            with self.assertRaises(ValueError):
                agent._repo_path(root, "../outside", (".",))
            with self.assertRaises(ValueError):
                agent._repo_path(root, ".env.local", (".",))
            (root / ".github").mkdir()
            (root / ".github" / "workflow.yml").write_text(
                "name: checks", encoding="utf-8"
            )
            self.assertEqual(
                agent._repo_path(root, ".github/workflow.yml", (".",)),
                root.resolve() / ".github" / "workflow.yml",
            )
            with self.assertRaises(ValueError):
                agent._repo_path(root, "safe/linked/file.py", (".",))

    def test_gateway_configuration_only_uses_settings_file_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            settings.write_text(
                json.dumps(
                    {
                        "model": "claude-sonnet-4-5",
                        "effortLevel": "medium",
                        "env": {
                            "ANTHROPIC_AUTH_TOKEN": "test-token-never-logged",
                            "ANTHROPIC_BASE_URL": "https://gateway.invalid/v1",
                            "UNRELATED_SECRET": "must-not-forward",
                        },
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.object(agent, "_settings_path", return_value=settings),
                patch.dict(
                    os.environ,
                    {
                        "ANTHROPIC_AUTH_TOKEN": "host-token-must-not-win",
                        "AWS_SECRET_ACCESS_KEY": "host-secret",
                    },
                ),
            ):
                environment, model, effort = agent._agent_config()

        self.assertEqual(environment["ANTHROPIC_AUTH_TOKEN"], "test-token-never-logged")
        self.assertEqual(
            environment["ANTHROPIC_BASE_URL"], "https://gateway.invalid/v1"
        )
        self.assertNotIn("UNRELATED_SECRET", environment)
        self.assertEqual(model, "claude-sonnet-4-5")
        self.assertEqual(effort, "medium")

    def test_missing_gateway_credentials_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = Path(temporary) / "settings.json"
            settings.write_text(
                json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://gateway.invalid"}}),
                encoding="utf-8",
            )
            with patch.object(agent, "_settings_path", return_value=settings):
                with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "must-not-be-used"}):
                    with self.assertRaisesRegex(
                        agent.AgentError, "authentication is missing"
                    ):
                        agent._agent_config()


class AgentRepoToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_lines_returns_bounded_numbered_context_from_large_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "App.tsx"
            source.write_text("\n".join(f"line {line}" for line in range(1, 300)), encoding="utf-8")
            _, tools = agent._make_repo_tools(root, ("src",), writable=False)
            read_lines = next(item for item in tools if item.name == "read_lines")

            result = await read_lines.handler(
                {"path": "App.tsx", "start_line": 80, "count": 3}
            )

        text = result["content"][0]["text"]
        self.assertIn("80 | line 80", text)
        self.assertIn("82 | line 82", text)
        self.assertNotIn("line 83", text)
        self.assertLess(len(text), 1_000)

    async def test_read_file_large_result_includes_read_lines_hint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bundle.js").write_bytes(b"x" * (agent.MAX_READ_BYTES + 1))
            _, tools = agent._make_repo_tools(root, (".",), writable=False)
            read_file = next(item for item in tools if item.name == "read_file")

            result = await read_file.handler({"path": "bundle.js"})

        self.assertTrue(result["is_error"])
        self.assertIn("read_lines", result["content"][0]["text"])

    def test_isolated_environment_masks_unapproved_host_variables(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(
                os.environ,
                {"AWS_SECRET_ACCESS_KEY": "hidden", "PATH": "/usr/bin"},
                clear=True,
            ):
                isolated = agent._isolated_environment(
                    Path(temporary), {"ANTHROPIC_AUTH_TOKEN": "configured"}
                )
        self.assertEqual(isolated["AWS_SECRET_ACCESS_KEY"], "")
        self.assertEqual(isolated["PATH"], "/usr/bin")
        self.assertEqual(isolated["ANTHROPIC_AUTH_TOKEN"], "configured")
        self.assertNotIn("hidden", isolated.values())


class AgentPhaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_propose_goal_accepts_optional_alignment_fields(self) -> None:
        response = {
            "goal": "Add a health endpoint",
            "acceptance": ["GET /health returns JSON"],
            "non_goals": ["Do not add authentication"],
            "clarifications": [{"question": "Which response code?", "answer": ""}],
        }
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(
                agent, "_ask_agent", new=AsyncMock(return_value=response)
            ):
                result = await agent.propose_goal(Path(temporary), "Add health", {})
        self.assertEqual(result, response)

    async def test_review_rejects_malformed_result_instead_of_reporting_clean(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(agent, "_ask_agent", new=AsyncMock(return_value={})):
                with self.assertRaisesRegex(
                    agent.AgentError, "invalid field 'findings'"
                ):
                    await agent.review(Path(temporary), {}, {}, "diff", [])


if __name__ == "__main__":
    unittest.main()
