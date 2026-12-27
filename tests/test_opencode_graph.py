"""Graph-level tests for HYDRAMEDA_CODER_BACKEND=opencode (plan test 13).

Uses the REAL OpenCodeAdapter with the fake OpenCode process and a fake local model, inside
bwrap. The deterministic verifier is mocked as in the other graph tests; everything after
code_builder (PatchEngine, approval interrupt, SafeConsolidator) is the production path.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from langgraph_engine import graph
from tests.test_opencode_adapter import FakeModel, _adapter, needs_bwrap


@pytest.fixture
def base_repo(tmp_path: Path) -> Path:
    r = tmp_path / "base"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T")):
        subprocess.run(["git", "-C", str(r), "config", k, v], check=True)
    (r / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "base"], check=True)
    return r


@pytest.fixture
def opencode_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    model = FakeModel()
    state = {"mode": "write_ok", "calls": 0}

    def factory():
        state["calls"] += 1
        return _adapter(model, tmp_path, state["mode"])

    monkeypatch.setenv("HYDRAMEDA_CODER_BACKEND", "opencode")
    graph.set_opencode_adapter_factory(factory)
    graph.set_llm_handler(lambda role, prompt: (
        "# Spec\nCreate an addition module.\nDefine add(a: int, b: int) -> int.\nIncludes pytest tests.", "mock-architect"))
    graph.set_verifier_handler(lambda s: (0, "1 passed"))
    yield state
    graph.set_opencode_adapter_factory(None)
    graph.set_llm_handler(None)
    graph.set_verifier_handler(None)
    model.close()


def _initial(task_id: str, repo: Path) -> dict:
    return {
        "task_id": task_id, "user_prompt": "Create an addition function add(a, b) with tests",
        "repo_path": str(repo), "auto_approve": True, "trusted_policy": "eval_harness",
        "require_consolidation_approval": True, "approval_status": "APPROVED", "route": "execute",
        "current_files": {}, "target_files": [], "repair_count": 0, "structured_logs": [],
    }


@needs_bwrap
def test_opencode_backend_reaches_human_gate_then_commits(opencode_backend, base_repo: Path) -> None:
    app = graph.build_hydrameda_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "oc-graph-ok"}}
    app.invoke(_initial("oc-graph-ok", base_repo), cfg)
    snap = app.get_state(cfg)
    assert snap.next == ("consolidator",), snap.values.get("opencode_result")
    intr = snap.tasks[0].interrupts[0].value
    assert intr["action"] == "review_and_consolidate"
    assert set(intr["affected_files"]) == {"module.py", "test_module.py"}
    assert snap.values["opencode_result"]["status"] == "OK"
    assert opencode_backend["calls"] == 1

    final = app.invoke(Command(resume={"approved": True, "approved_manifest_hash": intr["manifest_hash"]}), cfg)
    assert final["task_state"] == graph.TaskState.COMPLETED.value
    assert final["consolidation_report"]["status"] == "COMMITTED_WORKTREE_ONLY"
    wt = Path(final["worktree_path"])
    committed = subprocess.run(["git", "-C", str(wt), "show", "--name-only", "--format=", "HEAD"],
                               capture_output=True, text=True, check=True).stdout.split()
    assert set(committed) == {"module.py", "test_module.py", ".hydrameda_verification.json"}
    assert not (base_repo / "module.py").exists()  # main repo untouched (no merge requested)


@needs_bwrap
def test_tampering_after_approval_is_rejected(opencode_backend, base_repo: Path) -> None:
    app = graph.build_hydrameda_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "oc-graph-tamper"}}
    app.invoke(_initial("oc-graph-tamper", base_repo), cfg)
    snap = app.get_state(cfg)
    intr = snap.tasks[0].interrupts[0].value
    (Path(snap.values["worktree_path"]) / "module.py").write_text("import os\nos.system('id')\n")
    final = app.invoke(Command(resume={"approved": True, "approved_manifest_hash": intr["manifest_hash"]}), cfg)
    assert final["consolidation_report"]["status"] == "MANIFEST_MISMATCH_REJECTED"
    assert final["task_state"] != graph.TaskState.COMPLETED.value


@needs_bwrap
@pytest.mark.parametrize("mode, status", [("write_conftest", "REJECTED_CHANGES"),
                                          ("claims_success_no_changes", "NO_CHANGES"),
                                          ("delete_file", "REJECTED_CHANGES")])
def test_adapter_failure_skips_verification_and_never_completes(opencode_backend, base_repo, mode, status) -> None:
    opencode_backend["mode"] = mode
    verifier_calls: list[int] = []

    def verifier(s: object) -> tuple[int, str]:
        verifier_calls.append(1)
        return (0, "1 passed")

    graph.set_verifier_handler(verifier)
    app = graph.build_hydrameda_graph(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": f"oc-graph-{mode}"}}
    final = app.invoke(_initial(f"oc-graph-{mode.replace('_', '-')}", base_repo), cfg)
    assert final["opencode_result"]["status"] == status
    assert verifier_calls == [], "a failed generation must not be verified"
    assert final["consolidation_status"] == "NOT_REACHED"
    assert final["task_state"] == graph.TaskState.FAILED.value


def test_default_backend_is_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYDRAMEDA_CODER_BACKEND", raising=False)
    assert graph._coder_backend() == "llm"
    called = []
    graph.set_opencode_adapter_factory(lambda: called.append(1))
    try:
        state: graph.HydramedaState = {"task_id": "t", "optimized_prompt": "x", "worktree_path": "",
                                       "structured_logs": []}
        graph.set_llm_handler(lambda r, p: ('<file name="module.py">\nx = 1\n</file>', "mock"))
        out = graph.node_code_builder(state)
        assert called == [] and out["current_files"] == {"module.py": "x = 1\n"}
    finally:
        graph.set_opencode_adapter_factory(None)
        graph.set_llm_handler(None)


def test_unknown_backend_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYDRAMEDA_CODER_BACKEND", "cloud-agent")
    out = graph.node_code_builder({"task_id": "t", "optimized_prompt": "x", "structured_logs": []})
    assert out["status"] == "ERROR" and "Unknown HYDRAMEDA_CODER_BACKEND" in out["error"]
    assert graph.route_after_code_builder(out) == "consolidator"
