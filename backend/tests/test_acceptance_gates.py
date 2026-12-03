import pytest
from pydantic import ValidationError
from shuttle.models import Check
from shuttle.workflow import _verification_result
from shuttle.workspace import gate_paths, git, validate_baseline_files


def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    (root / "docker-images/app").mkdir(parents=True)
    (root / "docker-images/app/main.py").write_text("def health(): return 'ok'\n")
    (root / "test_app.py").write_text("assert True\n")
    (root / "scripts").mkdir()
    (root / "scripts/check.py").write_text("print('check')\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "baseline")
    base = git(root, "rev-parse", "HEAD")
    (root / "docker-images/app/main.py").write_text(
        "def health(): return 'ok'\ndef route(): return health()\n"
    )
    (root / "test_app.py").write_text("assert False\n")
    (root / "scripts/check.py").write_text("print('changed check')\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "candidate")
    tip = git(root, "rev-parse", "HEAD")
    return root, base, tip


def test_business_file_mentioned_in_command_is_not_a_baseline_gate(tmp_path):
    root, base, tip = repository(tmp_path)
    checks = [
        {
            "command": "python -c \"runpy.run_path('docker-images/app/main.py')\"",
        }
    ]

    assert gate_paths(root, base, tip, checks) == ["test_app.py"]


def test_nonstandard_scripts_require_explicit_baseline_declaration(tmp_path):
    root, base, tip = repository(tmp_path)

    assert gate_paths(root, base, tip, [{"command": "python scripts/check.py"}]) == [
        "test_app.py"
    ]
    assert gate_paths(
        root,
        base,
        tip,
        [
            {
                "command": "python scripts/check.py",
                "baseline_files": ["scripts/check.py"],
            }
        ],
    ) == ["scripts/check.py", "test_app.py"]


def test_legacy_check_and_declared_baseline_file_are_supported():
    old = Check(
        name="tests",
        profile="python",
        strategy="unit",
        command="pytest",
        acceptance=[1],
    )
    configured = Check(
        name="scripts",
        profile="python",
        strategy="unit",
        command="python check.py",
        baseline_files=["verification/check.py", "verification/check.py"],
        acceptance=[1],
    )
    assert old.baseline_files == []
    assert configured.baseline_files == ["verification/check.py"]
    with pytest.raises(ValidationError):
        Check(
            name="invalid",
            profile="python",
            strategy="unit",
            command="pytest",
            baseline_files=["../outside.py"],
            acceptance=[1],
        )


def test_candidate_and_baseline_results_keep_independent_evidence():
    candidate = {
        "status": "passed",
        "exit_code": 0,
        "log": "candidate passed",
        "runtime": {"image": "python"},
    }
    baseline = {"status": "failed", "exit_code": 1, "log": "baseline failed"}

    result = _verification_result(candidate, baseline, ["verification/check.py"])

    assert result["status"] == "failed"
    assert result["exit_code"] == 1
    assert result["verification"] == {
        "candidate": candidate,
        "baseline": baseline,
        "restored_files": ["verification/check.py"],
    }
    assert "candidate passed" in result["log"]
    assert "baseline failed" in result["log"]


def test_candidate_failure_does_not_claim_a_baseline_run():
    candidate = {"status": "failed", "exit_code": 2, "log": "candidate failed"}
    result = _verification_result(candidate, None, ["test_app.py"])

    assert result["status"] == "failed"
    assert result["exit_code"] == 2
    assert result["verification"]["baseline"] is None
    assert result["verification"]["restored_files"] == ["test_app.py"]


def test_baseline_file_validation_uses_literal_git_paths(tmp_path):
    root = tmp_path / "literal-repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    unusual = root / ":(glob)check.py"
    unusual.write_text("print('check')\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "baseline")
    base = git(root, "rev-parse", "HEAD")

    validate_baseline_files(root, base, [{"baseline_files": [":(glob)check.py"]}])


def test_aggregate_keeps_candidate_runtime_and_command_fields():
    candidate = {
        "status": "passed",
        "exit_code": 0,
        "log": "candidate passed",
        "runtime": {"image": "python"},
        "command": "pytest",
        "duration_seconds": 1.2,
    }
    result = {
        **candidate,
        **_verification_result(candidate, None, []),
    }

    assert result["runtime"] == {"image": "python"}
    assert result["command"] == "pytest"
    assert result["duration_seconds"] == 1.2
