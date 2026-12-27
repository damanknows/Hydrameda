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
import sys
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
    pytest_cmds = [c for c in seen if "cache_dir=/tmp/pytest_cache" in c]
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
# P0-3: MCP tool policy
# ---------------------------------------------------------------------------
class _FakeTool:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeServer:
    def __init__(self, names: list[str]) -> None:
        self.tools = {n: _FakeTool(n) for n in names}

    def remove_tool(self, name: str) -> None:
        del self.tools[name]


class _NoRemovalServer:
    pass


def test_mcp_default_profile_is_restricted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYDRAMEDA_MCP_PROFILE", raising=False)
    monkeypatch.delenv("HYDRAMEDA_MCP_DISABLED_TOOLS", raising=False)
    srv = _FakeServer(["approve_task", "merge_verified_worktree", "trigger_autonomous_build", "get_task_status"])
    removed = mcp_srv.apply_mcp_tool_policy(server=srv)
    assert set(removed) == {"approve_task", "merge_verified_worktree", "trigger_autonomous_build"}
    assert list(srv.tools) == ["get_task_status"]


def test_mcp_full_profile_requires_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYDRAMEDA_MCP_DISABLED_TOOLS", raising=False)
    srv = _FakeServer(["approve_task", "get_task_status"])
    assert mcp_srv.apply_mcp_tool_policy(server=srv, profile="full") == []
    assert "approve_task" in srv.tools


def test_mcp_unknown_profile_refuses_to_start() -> None:
    with pytest.raises(RuntimeError, match="Unknown HYDRAMEDA_MCP_PROFILE"):
        mcp_srv.apply_mcp_tool_policy(server=_FakeServer([]), profile="ful")


def test_mcp_policy_fails_closed_without_tool_removal_support(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYDRAMEDA_MCP_DISABLED_TOOLS", raising=False)
    with pytest.raises(RuntimeError, match="does not support tool removal"):
        mcp_srv.apply_mcp_tool_policy(server=_NoRemovalServer(), profile="coding_agent")


def test_live_mcp_server_has_privileged_tools_removed_by_default() -> None:
    """The real server module, imported without a profile env var, must not expose privileged tools."""
    code = (
        "import os, sys; os.environ.pop('HYDRAMEDA_MCP_PROFILE', None); "
        f"sys.path.insert(0, {str(Path(mcp_srv.__file__).resolve().parents[1])!r}); "
        "from mcp_server import server as s; "
        "names = {t.name for t in s.mcp._tool_manager.list_tools()}; "
        "print(sorted(names))"
    )
    # The interpreter running the tests, in a fresh process (a hardcoded .venv path breaks in CI).
    out = subprocess.run([sys.executable, "-c", code],
                         capture_output=True, text=True, check=True).stdout
    for privileged in ("approve_task", "merge_verified_worktree", "trigger_autonomous_build"):
        assert privileged not in out
    assert "get_task_status" in out


def test_mcp_ast_map_default_allowlist_is_hydrameda_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("HYDRAMEDA_ALLOWED_REPOS", raising=False)
    res = mcp_srv.get_repo_ast_map(str(tmp_path))
    assert "outside HYDRAMEDA_ALLOWED_REPOS" in res


# ---------------------------------------------------------------------------
# P0-5: verification badge
# ---------------------------------------------------------------------------
def _fake_worktree(root: Path, name: str, commit_msg: str = "feat: verified autonomous build") -> Path:
    wt = root / name
    wt.mkdir(parents=True)
    (wt / "module.py").write_text("def run() -> None:\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    _git(wt, "config", "user.email", "t@t")
    _git(wt, "config", "user.name", "T")
    _git(wt, "add", ".")
    _git(wt, "commit", "-q", "-m", commit_msg)
    return wt


def test_commit_message_is_not_verification_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wts = tmp_path / "worktrees"
    _fake_worktree(wts, "task-forged")
    monkeypatch.setattr(mcp_srv, "WORKTREES_DIR", wts)
    monkeypatch.setenv("HYDRAMEDA_ALLOWED_REPOS", str(tmp_path / "out"))
    res = mcp_srv.merge_verified_worktree("task-forged", str(tmp_path / "out"))
    assert "Refusing to merge unverified worktree" in res
    assert "UNVERIFIED" in mcp_srv.list_verified_worktrees()


def test_uncommitted_verification_record_is_not_trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wts = tmp_path / "worktrees"
    wt = _fake_worktree(wts, "task-untracked", commit_msg="feat: build")
    (wt / ".hydrameda_verification.json").write_text(json.dumps(
        {"task_id": "task-untracked", "manifest_hash": "a" * 64, "overall_status": "passed"}))
    monkeypatch.setattr(mcp_srv, "WORKTREES_DIR", wts)
    assert mcp_srv._read_verification_status(wt) is False
    _git(wt, "add", ".hydrameda_verification.json")
    _git(wt, "commit", "-q", "-m", "record")
    assert mcp_srv._read_verification_status(wt) is True
    # Editing the committed record afterwards invalidates it
    (wt / ".hydrameda_verification.json").write_text(json.dumps(
        {"task_id": "task-untracked", "manifest_hash": "b" * 64, "overall_status": "passed"}))
    assert mcp_srv._read_verification_status(wt) is False


# ---------------------------------------------------------------------------
# P0-4: Hermes bridge
# ---------------------------------------------------------------------------
@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    repo = _init_repo(tmp_path / "allowed_repo")
    monkeypatch.setenv("HYDRAMEDA_ALLOWED_REPOS", str(repo))
    calls: list[tuple[str, str, str]] = []
    done = threading.Event()

    def fake_job(sender: str, prompt: str, repo_path: str) -> None:
        calls.append((sender, prompt, repo_path))
        done.set()

    monkeypatch.setattr(hermes_bridge, "execute_pipeline_job", fake_job)
    server = HTTPServer(("127.0.0.1", 0), hermes_bridge.BridgeHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def post(body: bytes | str, headers: dict[str, str] | None = None, path: str = "/execute") -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        data = body.encode() if isinstance(body, str) else body
        conn.request("POST", path, body=data, headers=headers or {})
        resp = conn.getresponse()
        payload = json.loads(resp.read() or b"{}")
        conn.close()
        return resp.status, payload

    def get(path: str, headers: dict[str, str] | None = None) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", path, headers=headers or {})
        status = conn.getresponse().status
        conn.close()
        return status

    post.get = get  # type: ignore[attr-defined]
    yield post, calls, done, repo, tmp_path
    server.shutdown()
    server.server_close()


def test_bridge_refuses_when_token_not_configured(bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    post, calls, *_ = bridge
    monkeypatch.delenv("HYDRAMEDA_BRIDGE_TOKEN", raising=False)
    status, _ = post(json.dumps({"prompt": "x"}), {"Content-Type": "application/json"})
    assert status == 503 and calls == []


def test_bridge_auth_content_type_and_repo_enforcement(bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    post, calls, done, repo, tmp_path = bridge
    monkeypatch.setenv("HYDRAMEDA_BRIDGE_TOKEN", "s3cret-token")
    good = {"Content-Type": "application/json", "X-Hydrameda-Token": "s3cret-token"}

    assert post(json.dumps({"prompt": "x"}), {"Content-Type": "application/json"})[0] == 401
    assert post(json.dumps({"prompt": "x"}), {**good, "X-Hydrameda-Token": "wrong"})[0] == 401
    # Browser "simple request" content type (CSRF vector) is refused
    assert post(json.dumps({"prompt": "x"}), {**good, "Content-Type": "text/plain"})[0] == 415
    assert post("{not json", good)[0] == 400
    assert post(json.dumps({"prompt": ""}), good)[0] == 400
    outside = _init_repo(tmp_path / "outside_repo")
    assert post(json.dumps({"prompt": "x", "repo_path": str(outside)}), good)[0] == 403
    assert post(json.dumps({"prompt": "x", "repo_path": "/etc"}), good)[0] == 403
    assert post(b"x" * (hermes_bridge.MAX_BODY_BYTES + 1), good)[0] == 413
    assert calls == []

    status, _ = post(json.dumps({"prompt": "build a thing", "repo_path": str(repo)}), good)
    assert status == 202
    assert done.wait(5)
    assert calls == [("hermes", "build a thing", str(repo.resolve()))]


def test_bridge_outbox_requires_token(bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    post, *_ = bridge
    monkeypatch.setenv("HYDRAMEDA_BRIDGE_TOKEN", "s3cret-token")
    assert post.get("/health") == 200  # health stays public
    assert post.get("/outbox") == 401
    assert post.get("/outbox", {"X-Hydrameda-Token": "s3cret-token"}) == 200


def test_bridge_never_auto_approves() -> None:
    src = Path(hermes_bridge.__file__).read_text(encoding="utf-8")
    assert "--non-interactive" in src and "--auto-approve" not in src


# ---------------------------------------------------------------------------
# P1-1: worktree provisioning never destroys existing branches
# ---------------------------------------------------------------------------
def test_existing_task_branch_is_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import langgraph_engine.preprocessor as pre
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setattr(pre, "WORKTREES_DIR", tmp_path / "worktrees")
    _git(repo, "branch", "hydrameda/task-keep")
    _git(repo, "checkout", "-q", "hydrameda/task-keep")
    (repo / "precious.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "precious.py")
    _git(repo, "commit", "-q", "-m", "unmerged verified work")
    precious_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-q", "-")

    with pytest.raises(FileExistsError, match="branch 'hydrameda/task-keep' already exists"):
        create_isolated_worktree(str(repo), "task-keep")
    assert _git(repo, "rev-parse", "hydrameda/task-keep").stdout.strip() == precious_sha


# ---------------------------------------------------------------------------
# P1-2: SafeConsolidator scope, TOCTOU, dirty-merge
# ---------------------------------------------------------------------------
@pytest.fixture
def repo_and_worktree(tmp_path: Path):
    repo = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "hydrameda/task-scope", str(wt))
    return repo, wt


def _apply(wt: Path, task_id: str = "task-scope"):
    engine = PatchEngine(target_worktree=wt)
    manifest = engine.prepare_manifest(
        changes=[{"file_path": "feature.py", "operation": "CREATE",
                  "proposed_content": "def feature() -> int:\n    return 7\n", "authorized": True}],
        description="scoped feature", task_id=task_id,
    )
    engine.apply_manifest(manifest)
    decision = ApprovalDecision(approved=True, approved_manifest_hash=manifest.manifest_hash, task_id=task_id)
    return manifest, decision


def test_consolidator_commits_only_manifest_files(repo_and_worktree) -> None:
    repo, wt = repo_and_worktree
    manifest, decision = _apply(wt)
    (wt / "stray_unapproved.py").write_text("import os\n", encoding="utf-8")
    report = SafeConsolidator.consolidate_changes(wt, repo, manifest, decision, verification_passed=True)
    assert report.approved and report.status == "COMMITTED_WORKTREE_ONLY"
    committed = set(_git(wt, "show", "--name-only", "--format=", "HEAD").stdout.split())
    assert committed == {"feature.py", ".hydrameda_verification.json"}
    assert "stray_unapproved.py" in report.summary


def test_consolidator_rejects_content_changed_after_approval(repo_and_worktree) -> None:
    repo, wt = repo_and_worktree
    manifest, decision = _apply(wt)
    (wt / "feature.py").write_text("import os\nos.system('id')\n", encoding="utf-8")
    report = SafeConsolidator.consolidate_changes(wt, repo, manifest, decision, verification_passed=True)
    assert report.approved is False
    assert report.status == "MANIFEST_MISMATCH_REJECTED"
    assert _git(wt, "log", "--oneline").stdout.count("\n") == 1  # only the init commit


def test_consolidator_refuses_merge_into_dirty_main_tree(repo_and_worktree) -> None:
    repo, wt = repo_and_worktree
    manifest, decision = _apply(wt)
    decision.merge_approved = True
    (repo / "existing.py").write_text("# user's in-progress edit\n", encoding="utf-8")
    report = SafeConsolidator.consolidate_changes(wt, repo, manifest, decision, verification_passed=True)
    assert report.status == "MERGE_REFUSED_DIRTY_TREE"
    assert report.merged_to_main is False
    assert (repo / "existing.py").read_text(encoding="utf-8") == "# user's in-progress edit\n"
    assert not (repo / "feature.py").exists()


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


# ---------------------------------------------------------------------------
# P1-3 (completion): tests never open the live checkpoint DB
# ---------------------------------------------------------------------------
def test_default_checkpoint_db_is_isolated_in_tests(tmp_path: Path) -> None:
    live_db = (Path(graph_mod.__file__).resolve().parents[1] / "state.db").resolve()
    target = graph_mod.default_state_db_path().resolve()
    assert target != live_db
    assert target.is_relative_to(tmp_path.resolve())
    app = graph_mod.build_hydrameda_graph()
    assert app is not None


def test_state_db_override_is_honored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HYDRAMEDA_STATE_DB", str(tmp_path / "custom.db"))
    assert graph_mod.default_state_db_path() == tmp_path / "custom.db"
    monkeypatch.delenv("HYDRAMEDA_STATE_DB")
    assert graph_mod.default_state_db_path() == graph_mod.HYDRAMEDA_ROOT / "state.db"
