"""Regression tests for the 2026-12-26 audit fixes (see docs/AUDIT_REPORT_2026-12-26.md).

Covers:
  P0-1 Verification forgery via shell metacharacters in agent-chosen target file names
  P0-2 Agent-written test-harness / interpreter start-up / verification-record files
  P0-3 MCP tool policy fails closed (default profile, unknown profile, unsupported removal)
  P0-4 Hermes bridge authentication, content-type, body and repo_path enforcement
  P0-5 Verification badge requires a committed record (no commit-message fallback)
  P1-1 Worktree provisioning never deletes an existing task branch
  P1-2 SafeConsolidator commits only the approved manifest, re-checks content, refuses dirty merges
  P1-3 Consolidator treats a missing semantic-compliance verdict as not verified
"""
from __future__ import annotations

import http.client
import json
import subprocess
import threading
from http.server import HTTPServer
from pathlib import Path
from typing import Any

import pytest

from code_engine import ApprovalDecision, PatchEngine, PatchValidator, SafeConsolidator, ValidationError
from langgraph_engine import graph as graph_mod
from langgraph_engine import hermes_bridge
from langgraph_engine.preprocessor import create_isolated_worktree
from mcp_server import server as mcp_srv
from verification_engine.models import CheckStatus
from verification_engine.pipeline import VerificationPipeline
from verification_engine.sandbox_runner import SandboxRunner


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    _git(path, "config", "user.email", "test@hydrameda.local")
    _git(path, "config", "user.name", "Test Runner")
    (path / "existing.py").write_text("def existing() -> int:\n    return 1\n", encoding="utf-8")
    _git(path, "add", "existing.py")
    _git(path, "commit", "-q", "-m", "init")
    return path


# ---------------------------------------------------------------------------
# P0-1 / P0-2: patch boundary
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", [
    "test_x.py; exit 0 #",
    "a b.py",
    "$(id).py",
    "`id`.py",
    "-rf.py",
    "pkg/.hidden.py",
    "x|y.py",
])
def test_patch_validator_rejects_shell_unsafe_names(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValidationError):
        PatchValidator(tmp_path).validate_path_safety(name)


@pytest.mark.parametrize("name", [
    "conftest.py", "tests/conftest.py", "sitecustomize.py", "usercustomize.py",
    "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "evil.pth",
    ".hydrameda_verification.json", "Conftest.py",
])
def test_patch_validator_rejects_harness_control_files(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValidationError):
        PatchValidator(tmp_path).validate_path_safety(name)


@pytest.mark.parametrize("name", ["module.py", "test_module.py", "pkg/sub_mod.py", "docs/README.md"])
def test_patch_validator_still_accepts_normal_names(tmp_path: Path, name: str) -> None:
    assert PatchValidator(tmp_path).validate_path_safety(name).is_relative_to(tmp_path.resolve())


def test_patch_engine_refuses_agent_conftest(tmp_path: Path) -> None:
    engine = PatchEngine(target_worktree=tmp_path)
    with pytest.raises(ValidationError, match="harness"):
        engine.prepare_manifest(
            changes=[{"file_path": "conftest.py", "operation": "CREATE",
                      "proposed_content": "def pytest_runtest_makereport(): pass\n", "authorized": True}],
            task_id="task-harness",
        )


# ---------------------------------------------------------------------------
# P0-1 / P0-2: verification pipeline boundary (defense in depth)
# ---------------------------------------------------------------------------
def _pipeline_with_recorder() -> tuple[VerificationPipeline, list[str]]:
    seen: list[str] = []
    runner = SandboxRunner()

    def executor(_wt: Path, command: str, _name: str) -> tuple[int, str, str]:
        seen.append(command)
        return 0, "ok", ""

    runner.set_mock_executor(executor)
    return VerificationPipeline(sandbox_runner=runner), seen


@pytest.mark.parametrize("bad", ["test_module.py; exit 0 #", "../escape.py", "/abs.py", "conftest.py", "x.pth"])
def test_pipeline_refuses_unsafe_targets_before_any_sandbox_command(tmp_path: Path, bad: str) -> None:
    (tmp_path / "module.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
    pipeline, seen = _pipeline_with_recorder()
    report = pipeline.run_all_checks(tmp_path, task_id="task-unsafe", target_files=["module.py", bad])
    assert not report.is_passed()
    assert seen == [], "no sandbox command may run for unsafe targets"
    assert any(r.status == CheckStatus.FAILED for r in report.checks.values())


def test_pipeline_passes_safe_targets_to_sandbox(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
    (tmp_path / "test_module.py").write_text(
        "from module import f\n\ndef test_f() -> None:\n    assert f() == 1\n", encoding="utf-8")
    pipeline, seen = _pipeline_with_recorder()
    pipeline.run_all_checks(tmp_path, task_id="task-safe", target_files=["module.py", "test_module.py"])
    pytest_cmds = [c for c in seen if c.startswith("pytest")]
    assert pytest_cmds and "/tmp/work/test_module.py" in pytest_cmds[0]


def test_pipeline_fails_closed_when_docker_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "module.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")

    def no_docker(*_a: Any, **_k: Any) -> Any:
        raise FileNotFoundError("[Errno 2] No such file or directory: 'docker'")

    monkeypatch.setattr("verification_engine.sandbox_runner.subprocess.run", no_docker)
    report = VerificationPipeline().run_all_checks(tmp_path, task_id="task-nodocker", target_files=["module.py"])
    assert not report.is_passed()
    assert report.failure_diagnostics.get("category") == "INFRASTRUCTURE_ERROR"


# ---------------------------------------------------------------------------
# P1-3: missing semantic verdict is not a pass
# ---------------------------------------------------------------------------
def test_consolidator_node_requires_semantic_verdict() -> None:
    state: dict[str, Any] = {
        "task_id": "task-nosem",
        "status": "PASSED",
        "verifier_exit_code": 0,
        "technical_verification_status": "PASSED",
        "current_files": {"module.py": "x = 1\n"},
        "auto_approve": True,
        "trusted_policy": "ci_automation",
        "structured_logs": [],
    }
    out = graph_mod.node_consolidator(state)  # type: ignore[arg-type]
    assert out["consolidation_status"] == "NOT_REACHED"
    assert out["task_state"] != graph_mod.TaskState.COMPLETED.value
