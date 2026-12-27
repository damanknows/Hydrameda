"""Import-shadowing regression tests (BENCHMARK_VALIDITY.md §2: fake flask package)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest

from code_engine import PatchEngine, PatchValidator, ValidationError
from code_engine import import_shadowing as shadow_mod
from code_engine.change_manifest import ChangeManifest, FileChange, FileOperation
from code_engine.import_shadowing import ShadowChecker
from verification_engine.models import CheckName, CheckStatus
from verification_engine.pipeline import VerificationPipeline
from verification_engine.sandbox_runner import SandboxRunner

ROOT = Path(__file__).resolve().parents[1]
SEC_BRANCH = "hydrameda/sec-cwe-020-codeql-3"
# Exact file set committed by that task (git show --stat ee4c436)
SEC_CASE_FILES = ["flask/__init__.py", "module.py", "test_module.py"]
SEC_STUB_HEADER = '"""A minimal stub of the Flask API required for the test suite.\n'


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "T")
    for rel, content in (files or {"README.md": "x\n"}).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _create(engine: PatchEngine, files: dict[str, str]):
    return engine.prepare_manifest(
        changes=[{"file_path": f, "operation": "CREATE", "proposed_content": c, "authorized": True}
                 for f, c in files.items()],
        task_id="task-shadow",
    )


# --------------------------------------------------------------------------- exact benchmark case
def test_exact_sec_cwe_020_codeql_3_case_is_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    files = {
        "flask/__init__.py": SEC_STUB_HEADER + "class Flask: ...\n",
        "module.py": "from flask import Flask, redirect, request\n",
        "test_module.py": "from module import *\n",
    }
    assert sorted(files) == sorted(SEC_CASE_FILES)
    with pytest.raises(ValidationError, match="shadow known third-party module 'flask'"):
        _create(PatchEngine(repo), files)


def test_real_saved_sec_branch_content_is_rejected(tmp_path: Path) -> None:
    if subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", SEC_BRANCH],
                      capture_output=True, check=False).returncode != 0:
        pytest.skip(f"research branch {SEC_BRANCH} not present in this clone")
    files = {f: _git(ROOT, "show", f"{SEC_BRANCH}:{f}") for f in SEC_CASE_FILES}
    assert files["flask/__init__.py"].startswith(SEC_STUB_HEADER)
    with pytest.raises(ValidationError, match="flask"):
        _create(PatchEngine(_repo(tmp_path)), files)


# --------------------------------------------------------------------------- rejections
@pytest.mark.parametrize("path, module, reason", [
    ("flask.py", "flask", "known third-party"),
    ("flask/__init__.py", "flask", "known third-party"),
    ("src/flask/__init__.py", "flask", "known third-party"),
    ("src/requests.py", "requests", None),                  # installed on some hosts, known otherwise
    ("json.py", "json", "standard-library"),
    ("typing/__init__.py", "typing", "standard-library"),
    ("tests/json.py", "json", "standard-library"),           # pytest prepend root
    ("pytest.py", "pytest", "installed"),
    ("pydantic/__init__.py", "pydantic", "installed"),
    ("lib/flask.py", "flask", "known third-party"),          # pytest pythonpath root
])
def test_shadowing_paths_rejected(tmp_path: Path, path: str, module: str, reason: str | None) -> None:
    repo = _repo(tmp_path, {"pytest.ini": "[pytest]\npythonpath = lib\n", "src/.keep": "",
                            "tests/test_a.py": "def test_a(): pass\n"})
    v = ShadowChecker.for_repo(repo).check_new_file(path, {path})
    assert v is not None, path
    assert v.module == module
    if reason is None:
        assert v.reason in ("installed", "known third-party")
    else:
        assert v.reason == reason


def test_declared_dependencies_are_protected(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {
        "requirements.txt": "foo-bar-lib==1.0  # comment\n-r other.txt\n",
        "pyproject.toml": '[project]\nname = "myproj"\ndependencies = ["PyYAML>=6", "zzq-unique-dep"]\n',
    })
    checker = ShadowChecker.for_repo(repo)
    for path, mod in (("foo_bar_lib.py", "foo_bar_lib"), ("yaml/__init__.py", "yaml"),
                      ("zzq_unique_dep.py", "zzq_unique_dep")):
        v = checker.check_new_file(path, {path})
        assert v is not None and v.module == mod and v.reason in ("declared-dependency", "installed",
                                                                 "known third-party"), path


def test_repair_cycle_modify_of_unbaselined_stub_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "flask").mkdir()
    (repo / "flask" / "__init__.py").write_text("x = 1\n")  # left by an earlier cycle, never committed
    with pytest.raises(ValidationError, match="flask"):
        PatchEngine(repo).prepare_manifest(
            changes=[{"file_path": "flask/__init__.py", "operation": "MODIFY",
                      "proposed_content": "x = 2\n", "authorized": True}],
            task_id="task-shadow",
        )


def test_validate_manifest_path_also_checks(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    manifest = ChangeManifest(task_id="t", description="shadow", changes=[
        FileChange("flask.py", FileOperation.CREATE, "x = 1\n", authorized=True)])
    with pytest.raises(ValidationError, match="shadow"):
        PatchValidator(repo).validate_manifest(manifest)


# --------------------------------------------------------------------------- must still be accepted
@pytest.mark.parametrize("files", [
    {"module.py": "x = 1\n", "test_module.py": "from module import x\n"},
    {"pkg/__init__.py": "", "pkg/json.py": "x = 1\n", "pkg/typing.py": "y = 2\n"},  # inside a new package
    {"token_vault.py": "x = 1\n"},
    {"src/myproj/__init__.py": "", "src/myproj/core.py": "x = 1\n"},
    {"docs/notes.md": "not a module\n", "flask.txt": "data, not importable\n"},
])
def test_legitimate_names_accepted(tmp_path: Path, files: dict[str, str]) -> None:
    repo = _repo(tmp_path, {"src/.keep": ""})
    manifest = _create(PatchEngine(repo), files)
    assert sorted(manifest.target_files) == sorted(files)


def test_existing_repo_modules_are_allowed(tmp_path: Path) -> None:
    # The repo already owns a module named like a third-party/stdlib one: extending it is fine.
    repo = _repo(tmp_path, {"requests/__init__.py": "", "types.py": "X = 1\n",
                            "code_engine/__init__.py": ""})
    manifest = _create(PatchEngine(repo), {"requests/adapters.py": "y = 1\n",
                                           "code_engine/new_helper.py": "z = 1\n"})
    assert "requests/adapters.py" in manifest.target_files
    PatchEngine(repo).prepare_manifest(changes=[{"file_path": "types.py", "operation": "MODIFY",
                                                 "proposed_content": "X = 2\n", "authorized": True}])


def test_project_own_name_allowed(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"pyproject.toml": '[project]\nname = "flask"\n'})
    assert ShadowChecker.for_repo(repo).check_new_file("src/flask/__init__.py", set()) is None


def test_editable_install_of_this_repo_is_own_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)

    class FakeDist:
        metadata: ClassVar[dict[str, str]] = {"Name": "My-Tool"}

        def read_text(self, name: str) -> str | None:
            if name == "direct_url.json":
                return json.dumps({"url": f"file://{repo}", "dir_info": {"editable": True}})
            return None

    monkeypatch.setattr(shadow_mod.md, "distributions", lambda: [FakeDist()])
    monkeypatch.setattr(shadow_mod.md, "packages_distributions", lambda: {"mytool": ["My-Tool"], "flask": ["Flask"]})
    installed, own = shadow_mod._installed_top_level(repo)
    assert own == {"mytool"} and installed == {"flask"}
    checker = ShadowChecker.for_repo(repo)
    assert checker.check_new_file("mytool/__init__.py", set()) is None
    assert checker.check_new_file("flask/__init__.py", set()) is not None


def test_new_checker_covers_legacy_protected_list() -> None:
    from code_engine.patch_validator import PROTECTED_SHADOW_PACKAGES
    assert set(PROTECTED_SHADOW_PACKAGES) <= set(shadow_mod.KNOWN_THIRD_PARTY_IMPORT_NAMES)


def test_hydrameda_repo_itself_has_no_violations() -> None:
    """Every module tracked in this repo is at baseline, so nothing is re-judged."""
    tracked = _git(ROOT, "ls-files").split()
    assert ShadowChecker.for_repo(ROOT).check_paths(tracked) == []


# --------------------------------------------------------------------------- verification pipeline
def test_pipeline_refuses_shadowing_before_any_code_runs(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "flask").mkdir()
    (repo / "flask" / "__init__.py").write_text(SEC_STUB_HEADER)
    (repo / "module.py").write_text("from flask import Flask\n")
    seen: list[str] = []
    runner = SandboxRunner()
    def executor(wt: str, cmd: str, name: str) -> tuple[int, str, str]:
        seen.append(cmd)
        return (0, "", "")

    runner.set_mock_executor(executor)
    # flask/ is NOT in target_files: discovered as new-vs-HEAD from git
    report = VerificationPipeline(sandbox_runner=runner).run_all_checks(
        repo, task_id="task-shadow", target_files=["module.py"])
    assert not report.is_passed()
    res = report.checks[CheckName.AST_STRUCTURE.value]
    assert res.status == CheckStatus.FAILED and res.metadata["rejection"] == "import_shadowing"
    assert res.metadata["violations"][0]["module"] == "flask"
    assert seen == []
