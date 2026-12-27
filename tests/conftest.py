import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIVE_WORKTREES_DIR = (ROOT / "worktrees").resolve()
ENGINE = ROOT / "langgraph_engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))


def _is_within_temp_root(path: Path, allowed_root: Path) -> bool:
    """Returns True only if path is strictly contained within an allowed temporary root."""
    if path.is_symlink() or allowed_root.is_symlink():
        return False
    resolved_target = path.resolve()
    resolved_root = allowed_root.resolve()
    temp_base = Path(tempfile.gettempdir()).resolve()
    if resolved_root == LIVE_WORKTREES_DIR or resolved_root == ROOT.resolve():
        return False
    if resolved_target == LIVE_WORKTREES_DIR or resolved_target.is_relative_to(LIVE_WORKTREES_DIR):
        return False
    if not (resolved_root == temp_base or resolved_root.is_relative_to(temp_base)):
        return False
    return resolved_target != resolved_root and resolved_target.is_relative_to(resolved_root)


def safe_cleanup_ephemeral_worktree(target: Path, allowed_temp_root: Path) -> None:
    """Safely removes an ephemeral test worktree strictly inside allowed_temp_root."""
    if not _is_within_temp_root(target, allowed_temp_root):
        raise ValueError(
            f"Refusing to delete path outside designated temporary test root: {target}"
        )
    if target.exists() and target.is_dir():
        shutil.rmtree(target)


@pytest.fixture
def ephemeral_worktree_roots(tmp_path: Path) -> list[Path]:
    """Tracks explicitly registered temporary worktree directories within tmp_path."""
    return []


@pytest.fixture(autouse=True)
def isolate_live_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keeps tests from mutating the operator's live Hydrameda state.

    Without this, graph-level tests created worktrees under ROOT/worktrees, task branches in the
    live repository, reports in the real Obsidian vault, LanceDB re-syncs, and records in the real
    experience store. Redirects (test-only):
    - WORKTREES_DIR -> tmp_path/worktrees
    - worktree provisioning for the live ROOT repo -> a throwaway git repo in tmp_path
    - OBSIDIAN_VAULT_PATH -> tmp_path/vault; ObsidianRAG.sync_vault -> no-op
    - KnowledgeStore default path -> tmp_path/experience_store.json
    - default SqliteSaver checkpoint DB (HYDRAMEDA_STATE_DB) -> tmp_path/state.db
    """
    import importlib

    isolated = tmp_path / "_isolated"
    wt_root = isolated / "worktrees"
    sandbox_repo = isolated / "repo"
    vault = isolated / "vault"
    vault.mkdir(parents=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setenv("HYDRAMEDA_EXPERIENCE_STORE", str(isolated / "experience_store.json"))
    monkeypatch.setenv("HYDRAMEDA_STATE_DB", str(isolated / "state.db"))

    live_root = ROOT.resolve()
    for mod_name in ("preprocessor", "langgraph_engine.preprocessor"):
        mod = importlib.import_module(mod_name)
        monkeypatch.setattr(mod, "WORKTREES_DIR", wt_root)
        monkeypatch.setattr(mod.ObsidianRAG, "sync_vault", lambda self: 0)

    for mod_name in ("graph", "langgraph_engine.graph"):
        graph_mod = sys.modules.get(mod_name)
        if graph_mod is None:
            continue
        real_create = graph_mod.create_isolated_worktree

        def _redirected(repo_path: str, task_id: str, _real=real_create) -> str:
            if Path(repo_path).resolve() == live_root:
                repo_path = str(sandbox_repo)
            return _real(repo_path, task_id)

        monkeypatch.setattr(graph_mod, "create_isolated_worktree", _redirected)
    yield


@pytest.fixture(autouse=True)
def clean_test_worktrees(tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest):
    """Cleans only explicitly registered ephemeral test worktrees inside pytest's temporary root."""
    temp_base = tmp_path_factory.getbasetemp().resolve()
    registered: list[Path] = []
    if "ephemeral_worktree_roots" in request.fixturenames:
        registered = request.getfixturevalue("ephemeral_worktree_roots")

    yield

    for candidate in list(registered):
        if _is_within_temp_root(candidate, temp_base):
            safe_cleanup_ephemeral_worktree(candidate, temp_base)
