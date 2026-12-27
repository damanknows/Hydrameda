"""Isolated unit tests for Docker verifier infrastructure classification and safe worktree cleanup."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from tests.conftest import LIVE_WORKTREES_DIR, safe_cleanup_ephemeral_worktree
from verification_engine.models import CheckName, CheckResult, CheckStatus, InfraErrorCategory
from verification_engine.pipeline import VerificationPipeline
from verification_engine.sandbox_runner import SandboxConfig, SandboxRunner


def _make_worktree(tmp_path: Path) -> Path:
    wt = tmp_path / "ephemeral_wt"
    wt.mkdir(parents=True, exist_ok=True)
    (wt / "module.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    (wt / "test_module.py").write_text("from module import ok\n\n\ndef test_ok() -> None:\n    assert ok() == 1\n",
                                       encoding="utf-8")
    return wt


def _completed(args: list[str], rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=rc, stdout=stdout, stderr=stderr)


class TestDockerInfraClassification:
    """Verifies evidence-based Docker infrastructure error classification and cleanup guarantees."""

    def test_unique_container_names_and_no_rm_flag(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner(SandboxConfig(image="hydrameda-verifier:latest"))
        seen_cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(cmd)
            return _completed(cmd, rc=0, stdout="ok")

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
            res1 = runner.run_tool_check(wt, "ruff check /tmp/work", CheckName.RUFF)
            res2 = runner.run_tool_check(wt, "ruff check /tmp/work", CheckName.RUFF)

        run_cmds = [c for c in seen_cmds if c[:2] == ["docker", "run"]]
        assert len(run_cmds) == 2
        for c in run_cmds:
            assert "--rm" not in c
        name1 = res1.metadata["container_name"]
        name2 = res2.metadata["container_name"]
        assert name1.startswith("hydrameda-verify-")
        assert name2.startswith("hydrameda-verify-")
        assert name1 != name2

    @pytest.mark.parametrize(
        ("stderr_msg", "expected_cause"),
        [
            (
                "docker: Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
                InfraErrorCategory.DOCKER_DAEMON_UNAVAILABLE,
            ),
            (
                "Error response from daemon: client version 1.44 is too new. Docker API failure.",
                InfraErrorCategory.DOCKER_DAEMON_UNAVAILABLE,
            ),
            (
                "Unable to find image 'hydrameda-verifier:latest' locally\ndocker: pull access denied",
                InfraErrorCategory.VERIFIER_IMAGE_MISSING,
            ),
            (
                "docker: Error response from daemon: permission denied while opening mount.",
                InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR,
            ),
        ],
    )
    def test_exit_125_classified_by_evidence(
        self, tmp_path: Path, stderr_msg: str, expected_cause: InfraErrorCategory
    ) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=125, stderr=stderr_msg)
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=1, stderr="Error: No such object")
            if cmd[:2] == ["docker", "rm"]:
                return _completed(cmd, rc=1, stderr="Error: No such container")
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
            res = runner.run_tool_check(wt, "ruff check /tmp/work", CheckName.RUFF)

        assert res.status == CheckStatus.FAILED
        assert res.exit_code == 125
        assert res.metadata["infra_cause"] == expected_cause.value

    def test_exit_125_ambiguous_probes_startup_and_unknown(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_run_startup(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=125, stderr="unexpected container creation error")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=1, stderr="No such object")
            if cmd[:2] == ["docker", "info"]:
                return _completed(cmd, rc=0, stdout="ok")
            if cmd[:3] == ["docker", "image", "inspect"]:
                return _completed(cmd, rc=0, stdout="[]")
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run_startup):
            res = runner.run_tool_check(wt, "ruff check /tmp/work", CheckName.RUFF)
        assert res.metadata["infra_cause"] == InfraErrorCategory.CONTAINER_STARTUP_FAILED.value

        def fake_run_unknown(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=125, stderr="unclassified docker exit")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=0, stdout=json.dumps({"Status": "created", "ExitCode": 125, "OOMKilled": False, "Error": ""}))
            if cmd[:2] == ["docker", "info"]:
                return _completed(cmd, rc=0)
            if cmd[:3] == ["docker", "image", "inspect"]:
                return _completed(cmd, rc=0)
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run_unknown):
            res2 = runner.run_tool_check(wt, "ruff check /tmp/work", CheckName.RUFF)
        assert res2.metadata["infra_cause"] == InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE.value

    @pytest.mark.parametrize(
        ("exit_code", "stderr_msg", "expected"),
        [
            (126, "OCI runtime exec failed: permission denied", InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR),
            (127, "starting container process caused: exec: not found", InfraErrorCategory.CONTAINER_STARTUP_FAILED),
        ],
    )
    def test_exit_126_127_classification(
        self, tmp_path: Path, exit_code: int, stderr_msg: str, expected: InfraErrorCategory
    ) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=exit_code, stderr=stderr_msg)
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=1)
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
            res = runner.run_tool_check(wt, "pytest", CheckName.PYTEST)
        assert res.metadata["infra_cause"] == expected.value

    def test_exit_137_requires_oom_killed_true(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def run_with_state(inspect_rc: int, state_obj: dict[str, Any] | None) -> CheckResult:
            def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["docker", "run"]:
                    return _completed(cmd, rc=137, stderr="Killed")
                if cmd[:2] == ["docker", "inspect"]:
                    return _completed(cmd, rc=inspect_rc, stdout=json.dumps(state_obj) if state_obj else "")
                return _completed(cmd, rc=0)

            with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
                return runner.run_tool_check(wt, "pytest", CheckName.PYTEST)

        oom_true = run_with_state(0, {"Status": "exited", "ExitCode": 137, "OOMKilled": True, "Error": ""})
        assert oom_true.metadata["infra_cause"] == InfraErrorCategory.RESOURCE_EXHAUSTION.value

        oom_false = run_with_state(0, {"Status": "exited", "ExitCode": 137, "OOMKilled": False, "Error": ""})
        assert oom_false.metadata["infra_cause"] == InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE.value

        inspect_fail = run_with_state(1, None)
        assert inspect_fail.metadata["infra_cause"] == InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE.value

    def test_host_timeout_vs_container_exit_124(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()
        calls: list[list[str]] = []

        def fake_timeout(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[:2] == ["docker", "run"]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=5.0, output=b"partial", stderr=b"slow")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=0, stdout=json.dumps({"Status": "exited", "ExitCode": 137, "OOMKilled": False, "Error": ""}))
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_timeout):
            res_timeout = runner.run_tool_check(wt, "pytest", CheckName.PYTEST, custom_timeout=5.0)
        assert res_timeout.metadata["infra_cause"] == InfraErrorCategory.VERIFICATION_TIMEOUT.value
        assert res_timeout.metadata["cleanup_status"] == "removed"
        assert "timed out" in (res_timeout.diagnostic or "").lower()
        assert any(c[:2] == ["docker", "kill"] for c in calls)
        assert any(c[:3] == ["docker", "rm", "-f"] for c in calls)
        assert not any(c[:2] == ["docker", "inspect"] for c in calls)

        def fake_124(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=124, stderr="inner tool exited 124")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=0, stdout=json.dumps({"Status": "exited", "ExitCode": 124, "OOMKilled": False, "Error": ""}))
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_124):
            res_124 = runner.run_tool_check(wt, "pytest", CheckName.PYTEST)
        assert res_124.metadata["infra_cause"] == InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE.value

    def test_timeout_three_response_sequence_no_inspect(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner(SandboxConfig(timeout_seconds=0.1))

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                subprocess.TimeoutExpired(cmd=["docker", "run"], timeout=0.1),
                MagicMock(returncode=0),  # docker kill
                MagicMock(returncode=0),  # docker rm -f
            ]
            res = runner.run_tool_check(wt, "pytest", CheckName.PYTEST, custom_timeout=0.1)

        assert res.status == CheckStatus.FAILED
        assert res.exit_code == 124
        assert res.metadata["infra_cause"] == InfraErrorCategory.VERIFICATION_TIMEOUT.value
        assert res.metadata["cleanup_status"] == "removed"
        assert "timed out" in (res.diagnostic or "").lower()
        cmds = [call[0][0] for call in mock_run.call_args_list]
        assert [c[:2] for c in cmds] == [["docker", "run"], ["docker", "kill"], ["docker", "rm"]]

    def test_timeout_cleanup_exception_does_not_mask_primary_result(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner(SandboxConfig(timeout_seconds=0.1))

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=0.1)
            if cmd[:2] == ["docker", "kill"]:
                return _completed(cmd, rc=0)
            if cmd[:2] == ["docker", "rm"]:
                raise RuntimeError("cleanup boom sk-secret1234567890abcdef")
            raise AssertionError(f"Unexpected command during host timeout: {cmd}")

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
            res = runner.run_tool_check(wt, "pytest", CheckName.PYTEST, custom_timeout=0.1)

        assert res.status == CheckStatus.FAILED
        assert res.exit_code == 124
        assert res.metadata["infra_cause"] == InfraErrorCategory.VERIFICATION_TIMEOUT.value
        assert "timed out" in (res.diagnostic or "").lower()
        assert res.metadata["cleanup_status"] == "failed"
        assert "[REDACTED_API_KEY]" in (res.metadata["cleanup_error"] or "")
        assert "sk-secret" not in (res.metadata["cleanup_error"] or "")

    @pytest.mark.parametrize(
        "inspect_stdout",
        [
            "{not valid json",
            "[]",
            "123",
            MagicMock(),
        ],
    )
    def test_malformed_and_nondict_inspect_responses_fail_safely(
        self, tmp_path: Path, inspect_stdout: Any
    ) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_run(cmd: list[str], **_kwargs: Any) -> Any:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=137, stderr="Killed")
            if cmd[:2] == ["docker", "inspect"]:
                return MagicMock(returncode=0, stdout=inspect_stdout)
            if cmd[:2] == ["docker", "rm"]:
                return _completed(cmd, rc=0)
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_run):
            res = runner.run_tool_check(wt, "pytest", CheckName.PYTEST)

        assert res.status == CheckStatus.FAILED
        assert res.exit_code == 137
        assert "container_state" not in res.metadata
        assert res.metadata["infra_cause"] == InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE.value
        assert res.metadata["cleanup_status"] == "removed"

    def test_cleanup_failure_preserved_without_masking_primary_result(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_pass_rm_fail(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=0, stdout="1 passed")
            if cmd[:2] == ["docker", "rm"]:
                return _completed(cmd, rc=1, stderr="Error removing container with token sk-secret1234567890abcdef")
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_pass_rm_fail):
            res_pass = runner.run_tool_check(wt, "pytest", CheckName.PYTEST)
        assert res_pass.status == CheckStatus.PASSED
        assert res_pass.exit_code == 0
        assert res_pass.metadata["cleanup_status"] == "failed"
        assert "sk-secret" not in res_pass.metadata["cleanup_error"]
        assert "[REDACTED_API_KEY]" in res_pass.metadata["cleanup_error"]

        def fake_code_fail_rm_fail(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=1, stdout="FAILED test_x", stderr="Bearer secret_token_xyz_12345678")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=0, stdout=json.dumps({"Status": "exited", "ExitCode": 1, "OOMKilled": False, "Error": ""}))
            if cmd[:2] == ["docker", "rm"]:
                return _completed(cmd, rc=1, stderr="cannot remove busy container")
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_code_fail_rm_fail):
            res_fail = runner.run_tool_check(wt, "pytest", CheckName.PYTEST)
        assert res_fail.status == CheckStatus.FAILED
        assert "infra_cause" not in res_fail.metadata
        assert res_fail.metadata["cleanup_status"] == "failed"
        assert "secret_token_xyz_12345678" not in (res_fail.diagnostic or "")

    def test_pipeline_reports_infrastructure_error_not_syntax_error(self, tmp_path: Path) -> None:
        wt = _make_worktree(tmp_path)
        runner = SandboxRunner()

        def fake_missing(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[:2] == ["docker", "run"]:
                return _completed(cmd, rc=125, stderr="Unable to find image 'hydrameda-verifier:latest' locally")
            if cmd[:2] == ["docker", "inspect"]:
                return _completed(cmd, rc=1)
            return _completed(cmd, rc=0)

        with patch("verification_engine.sandbox_runner.subprocess.run", side_effect=fake_missing):
            pipeline = VerificationPipeline(sandbox_runner=runner)
            report = pipeline.run_all_checks(wt, task_id="infra-check-1", fail_fast=True)

        assert report.overall_status == "failed"
        assert report.failure_diagnostics["category"] == "INFRASTRUCTURE_ERROR"
        assert report.failure_diagnostics["infra_cause"] == InfraErrorCategory.VERIFIER_IMAGE_MISSING.value


class TestWorktreeCleanupIsolation:
    """Proves conftest cleanup cannot target live repository worktrees."""

    def test_refuses_live_worktree_and_external_paths(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="outside designated temporary"):
            safe_cleanup_ephemeral_worktree(LIVE_WORKTREES_DIR / "task-live-001", tmp_path)

        with pytest.raises(ValueError, match="outside designated temporary"):
            safe_cleanup_ephemeral_worktree(LIVE_WORKTREES_DIR / "test-live-001", LIVE_WORKTREES_DIR)

        outside = tmp_path.parent / "outside_dir"
        with pytest.raises(ValueError, match="outside designated temporary"):
            safe_cleanup_ephemeral_worktree(outside, tmp_path)

        link = tmp_path / "symlink_wt"
        link.symlink_to(LIVE_WORKTREES_DIR)
        with pytest.raises(ValueError, match="outside designated temporary"):
            safe_cleanup_ephemeral_worktree(link, tmp_path)

    def test_allows_cleanup_inside_tmp_path(self, tmp_path: Path, ephemeral_worktree_roots: list[Path]) -> None:
        ephem = tmp_path / "task-ephemeral"
        ephem.mkdir()
        (ephem / "a.py").write_text("x = 1\n", encoding="utf-8")
        ephemeral_worktree_roots.append(ephem)
        assert ephem.exists()
        safe_cleanup_ephemeral_worktree(ephem, tmp_path)
        assert not ephem.exists()
