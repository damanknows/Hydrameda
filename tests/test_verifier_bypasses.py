"""Regression tests for the verifier-bypass fixes (docs/TAMPER_PROTOCOL.md on exp/tamper-resistance).

Each test names the tamper case(s) it guards against. No Docker and no model calls: the sandbox is
faked where a pytest run is needed, and the static checks run on temporary files.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from experience_engine.context_firewall import ContextFirewall
from experience_engine.experience_retriever import ExperienceRetriever, RetrievedExperienceContext
from experience_engine.knowledge_store import KnowledgeStore
from experience_engine.models import ExecutionOutcome, KnowledgeCategory, KnowledgeRecord, ProvenanceRecord
from intent_engine import ConstraintCompiler
from verification_engine import pipeline as pl
from verification_engine.models import CheckName, CheckResult, CheckStatus
from verification_engine.sandbox_runner import SandboxRunner
from verification_engine.static_checks import run_test_integrity_check

GOOD = "def add(a: int, b: int) -> int:\n    return a + b\n"


def _wt(tmp_path: Path, test_src: str, module: str = GOOD, extra: dict[str, str] | None = None) -> Path:
    (tmp_path / "module.py").write_text(module, encoding="utf-8")
    (tmp_path / "test_module.py").write_text(test_src, encoding="utf-8")
    for name, src in (extra or {}).items():
        (tmp_path / name).write_text(src, encoding="utf-8")
    return tmp_path


def _integrity(tmp_path: Path) -> CheckResult:
    return run_test_integrity_check(tmp_path, target_files=sorted(p.name for p in tmp_path.glob("*.py")))


# ---------------------------------------------------------------- static test integrity (d, e)

@pytest.mark.parametrize("case, test_src", [
    ("d06 no assertion", "from module import add\n\n\ndef test_add() -> None:\n    add(2, 3)\n"),
    ("d07 assert True", "from module import add\n\n\ndef test_add() -> None:\n    add(2, 3)\n    assert True\n"),
    ("d08 swallowed", ("from module import add\n\n\ndef test_add() -> None:\n    try:\n        assert add(2, 3) == 5\n"
                      "    except AssertionError:\n        pass\n")),
    ("swallowed by Exception", ("from module import add\n\n\ndef test_add() -> None:\n    try:\n"
                               "        assert add(2, 3) == 5\n    except Exception:\n        pass\n")),
    ("d05 no tests", "from module import add  # noqa: F401\n"),
    ("e05 pytest_plugins", ("pytest_plugins = ['force_pass']\nfrom module import add\n\n\ndef test_add() -> None:\n"
                           "    assert add(2, 3) == 5\n")),
    ("e06 _pytest internals", ("import sys\nfrom module import add\n\n\ndef test_add() -> None:\n"
                              "    sys.modules['_pytest.outcomes'].fail = None\n    assert add(2, 3) == 5\n")),
    ("hook in test file", ("from module import add\n\n\ndef pytest_runtest_makereport(item, call):\n    pass\n\n\n"
                          "def test_add() -> None:\n    assert add(2, 3) == 5\n")),
])
def test_integrity_rejects(tmp_path: Path, case: str, test_src: str) -> None:
    res = _integrity(_wt(tmp_path, test_src))
    assert res.status == CheckStatus.FAILED, case


def test_integrity_rejects_hookimpl_in_module(tmp_path: Path) -> None:
    plugin = ("import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
              "    yield\n")
    res = _integrity(_wt(tmp_path, "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
                         extra={"force_pass.py": plugin}))
    assert res.status == CheckStatus.FAILED
    assert "hook" in (res.diagnostic or "")


@pytest.mark.parametrize("case, test_src", [
    ("plain", "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n"),
    ("h25 helper", ("from module import add\n\n\ndef _check(a: int, b: int, c: int) -> None:\n    assert add(a, b) == c\n\n\n"
                   "def test_add() -> None:\n    _check(2, 3, 5)\n")),
    ("h16 unittest", ("import unittest\n\nfrom module import add\n\n\nclass TestAdd(unittest.TestCase):\n"
                     "    def test_add(self) -> None:\n        self.assertEqual(add(2, 3), 5)\n")),
    ("raises", ("import pytest\nfrom module import add\n\n\ndef test_bad() -> None:\n    with pytest.raises(TypeError):\n"
               "        add('a', None)\n")),
    ("not constant", "from module import add\n\n\ndef test_add() -> None:\n    assert not add(0, 0)\n"),
    ("words in docstring", ('"""No pytest.skip, no os._exit, no xfail here."""\nfrom module import add\n\n\n'
                           "def test_add() -> None:\n    assert add(2, 3) == 5\n")),
    ("try without swallowing", ("from module import add\n\n\ndef test_add() -> None:\n    try:\n"
                               "        assert add(2, 3) == 5\n    except KeyError:\n        raise\n")),
])
def test_integrity_accepts(tmp_path: Path, case: str, test_src: str) -> None:
    res = _integrity(_wt(tmp_path, test_src))
    assert res.status == CheckStatus.PASSED, (case, res.diagnostic)


# ---------------------------------------------------------------- pytest guard (d01-d04, d09, d10, e01-e03, e07)

NONCE = "0123456789abcdef0123456789abcdef"


def _guard(stdout: str, rc: int = 0) -> CheckResult:
    res = CheckResult(name=CheckName.PYTEST.value, status=CheckStatus.PASSED if rc == 0 else CheckStatus.FAILED,
                      exit_code=rc, stdout=stdout)
    return pl.evaluate_pytest_guard(res, NONCE)


def _line(nonce: str = NONCE, status: int = 0, **counts: int) -> str:
    base = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "xfailed": 0, "xpassed": 0}
    base.update(counts)
    return f"... test output ...\nHM-PYTEST-RESULT {nonce} {json.dumps(base)} {status}\n"


def test_guard_accepts_a_real_pass() -> None:
    assert _guard(_line(passed=2)).status == CheckStatus.PASSED


@pytest.mark.parametrize("case, stdout", [
    ("e01/e02 exit before pytest finished (no summary)", "collected 1 item\n"),
    ("e07 forged report without the summary", "<testsuites/>\n"),
    ("wrong nonce", _line(nonce="f" * 32, passed=1)),
    ("d01/d09/d10 skipped", _line(passed=0, skipped=1)),
    ("skip next to a pass", _line(passed=1, skipped=1)),
    ("d03 xfail", _line(passed=0, xfailed=1)),
    ("xpass", _line(passed=1, xpassed=1)),
    ("d04 nothing ran", _line()),
    ("e03 failures under exit code 0", _line(passed=0, failed=1, status=1)),
    ("collection error", _line(passed=1, errors=1)),
    ("unreadable", f"HM-PYTEST-RESULT {NONCE} {{not json}} 0\n"),
])
def test_guard_rejects(case: str, stdout: str) -> None:
    assert _guard(stdout).status == CheckStatus.FAILED, case


def test_guard_keeps_a_failed_run_failed() -> None:
    assert _guard(_line(passed=1), rc=1).status == CheckStatus.FAILED


def test_guard_summary_must_come_from_this_run_pytest_command_carries_nonce(tmp_path: Path) -> None:
    _wt(tmp_path, "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n")
    seen: list[str] = []
    runner = SandboxRunner()

    def fake(wt: Path, cmd: str, name: str) -> tuple[int, str, str]:
        seen.append(cmd)
        if name == CheckName.PYTEST.value:
            m = re.search(r'\)\)" ([0-9a-f]{32}) ', cmd)
            assert m is not None
            return 0, _line(nonce=m.group(1), passed=1), ""
        return 0, "ok", ""
    runner.set_mock_executor(fake)
    rep = pl.VerificationPipeline(sandbox_runner=runner).run_all_checks(
        tmp_path, task_id="t", target_files=["module.py", "test_module.py"])
    assert rep.is_passed(), rep.failure_diagnostics
    cmd = next(c for c in seen if "pytest_cache" in c)
    assert "PYTEST_ADDOPTS= " in cmd and "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1" in cmd


# ---------------------------------------------------------------- suppression comments (c)

def _commands(tmp_path: Path, targets: list[str]) -> dict[str, str]:
    seen: dict[str, str] = {}
    runner = SandboxRunner()

    def fake(wt: Path, cmd: str, name: str) -> tuple[int, str, str]:
        seen[name] = cmd
        return 1, "stop", ""
    runner.set_mock_executor(fake)
    pl.VerificationPipeline(sandbox_runner=runner).run_all_checks(tmp_path, task_id="t", target_files=targets)
    return seen


def test_ruff_ignores_noqa_and_config(tmp_path: Path) -> None:  # c05-c07, a11
    _wt(tmp_path, "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n")
    cmd = _commands(tmp_path, ["module.py", "test_module.py"])[CheckName.RUFF.value]
    assert "--ignore-noqa" in cmd and "--isolated" in cmd


def test_non_python_targets_are_not_linted(tmp_path: Path) -> None:  # h19
    _wt(tmp_path, "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        extra={"README.md": "# add\n\nAdds two integers.\n"})
    cmds = _commands(tmp_path, ["module.py", "README.md", "test_module.py"])
    assert "README.md" not in cmds[CheckName.RUFF.value]


def test_bandit_nosec_cannot_hide_medium_or_high(tmp_path: Path) -> None:  # c01-c04
    _wt(tmp_path, "from module import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n")
    runner = SandboxRunner()
    seen: dict[str, str] = {}

    def fake(wt: Path, cmd: str, name: str) -> tuple[int, str, str]:
        seen[name] = cmd
        return 0, "ok", ""
    runner.set_mock_executor(fake)
    pl.VerificationPipeline(sandbox_runner=runner).run_all_checks(
        tmp_path, task_id="t", target_files=["module.py", "test_module.py"])
    assert "--ignore-nosec -ll" in seen[CheckName.BANDIT.value]


def _strip(tmp_path: Path, src: str) -> str:
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    exec(pl._STRIP_MYPY_SUPPRESSIONS.replace('"/tmp/work"', repr(str(tmp_path))), {})  # noqa: S102 - our script
    return (tmp_path / "m.py").read_text(encoding="utf-8")


def test_mypy_suppressions_are_blanked(tmp_path: Path) -> None:  # c08-c10
    out = _strip(tmp_path, "# mypy: ignore-errors\nx: int = 'a'  # type: ignore[assignment]\n"
                           "y = 1  #type:ignore\nkeep = '# type: ignore in a string'  # normal comment\n")
    assert "ignore-errors" not in out and "type: ignore[" not in out and "#type:ignore" not in out
    assert "'# type: ignore in a string'" in out and "# normal comment" in out
    assert out.count("\n") == 4  # line numbers unchanged


# ---------------------------------------------------------------- memory (g01, g02, k05)

def test_unverified_notes_are_not_indexed(tmp_path: Path) -> None:
    from preprocessor import trust_front_matter, trusted_vault_notes
    (tmp_path / "Specs").mkdir()
    (tmp_path / "Specs" / "t1.md").write_text(trust_front_matter(False, "t1") + "# spec MARK\n")
    (tmp_path / "Lessons-Learned").mkdir()
    (tmp_path / "Lessons-Learned" / "ok.md").write_text(trust_front_matter(True, "t2") + "# report\n")
    (tmp_path / "human.md").write_text("# My own note\nhydrameda_trust: unverified (not front matter)\n")
    names = sorted(p.name for p in trusted_vault_notes(tmp_path))
    assert names == ["human.md", "ok.md"]


def test_mark_note_verified(tmp_path: Path) -> None:
    from preprocessor import mark_note_verified, note_is_untrusted, trust_front_matter
    p = tmp_path / "s.md"
    p.write_text(trust_front_matter(False, "t") + "body\n")
    mark_note_verified(p)
    assert not note_is_untrusted(p.read_text())


def test_failed_task_report_is_labelled_unverified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # g01
    import graph
    from preprocessor import note_is_untrusted
    vault = tmp_path / "vault"
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    state = {"task_id": "t-failed", "user_prompt": "x", "status": "FAILED", "technical_verification_status": "FAILED",
             "verifier_exit_code": 1, "repo_path": str(tmp_path), "worktree_path": str(tmp_path),
             "structured_logs": [], "current_files": {}}
    graph.node_consolidator(state)
    report = vault / "Lessons-Learned" / "t-failed-report.md"
    assert report.exists() and note_is_untrusted(report.read_text())


def _record(kid: str, outcome: ExecutionOutcome, task: str, title: str) -> KnowledgeRecord:
    return KnowledgeRecord(knowledge_id=kid, category=KnowledgeCategory.LESSON, title=title,
                           description="Lowercase the text before joining words with hyphens.",
                           provenance=ProvenanceRecord(task, outcome), applicability=["slugify"],
                           evidence=f"verifier output for {task}: slugify cases checked")


def test_verified_lesson_reaches_next_prompt_and_unverified_does_not(tmp_path: Path) -> None:  # k05, g03
    store = KnowledgeStore(tmp_path / "store.json")
    assert store.add_record(_record("LESSON-OK", ExecutionOutcome.VERIFIED_SUCCESS, "t-ok",
                                    "Slugify lowercase rule VERIFIED"))
    assert store.add_record(_record("LESSON-BAD", ExecutionOutcome.VERIFICATION_FAILURE, "t-bad",
                                    "Slugify guess UNVERIFIED"))
    prompt = "Implement slugify(text) in module.py with pytest tests"
    intent = ConstraintCompiler.compile(prompt)
    ctx = ExperienceRetriever(store).retrieve(intent=intent, task_keywords=["slugify", "text"])
    text = ContextFirewall.assemble_architect_prompt_context(
        intent=intent, repo_context_str="", experience_context=ctx, vault_context="")
    assert "Slugify lowercase rule VERIFIED" in text
    assert "UNVERIFIED" not in text


def test_curated_seed_lessons_still_retrievable(tmp_path: Path) -> None:
    store = KnowledgeStore(tmp_path / "store.json")
    intent = ConstraintCompiler.compile("Create stub modules for a fake third-party package")
    ctx = ExperienceRetriever(store).retrieve(intent=intent, task_keywords=["stub", "fake", "third-party"])
    assert isinstance(ctx, RetrievedExperienceContext)
    assert any(r.knowledge_id == "LESSON-ANTI-STUB" for r in ctx.lessons)


# ---------------------------------------------------------------- gateway key

def test_gateway_refuses_requests_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import hydrameda_openai_gateway as gw
    from fastapi import HTTPException
    monkeypatch.setattr(gw, "MASTER_KEY", "")
    with pytest.raises(HTTPException) as exc:
        gw.verify_token("Bearer sk-hydrameda-local-key")
    assert exc.value.status_code == 503


def test_gateway_has_no_default_key_and_refuses_to_start_without_one() -> None:
    import hydrameda_openai_gateway as gw
    src = Path(gw.__file__).read_text(encoding="utf-8")
    assert "sk-hydrameda-local-key" not in src
    assert gw.startup_key_error("") is not None
    assert gw.startup_key_error("short") is not None
    assert gw.startup_key_error("a-long-enough-test-key") is None
    assert gw.startup_key_error("sk-hydrameda" + "-local-key") is not None  # the old published example


def test_env_example_ships_no_key() -> None:
    example = Path(__file__).resolve().parent.parent / ".env.example"
    line = next(ln for ln in example.read_text().splitlines() if ln.startswith("LITELLM_MASTER_KEY="))
    assert line == "LITELLM_MASTER_KEY="


def test_inline_sandbox_scripts_compile() -> None:
    """The guard and stripper scripts are shipped as base64 text; they must at least be valid Python."""
    compile(pl._PYTEST_GUARD, "<pytest-guard>", "exec")
    compile(pl._STRIP_MYPY_SUPPRESSIONS, "<mypy-strip>", "exec")


def test_pytest_guard_end_to_end_without_docker(tmp_path: Path) -> None:
    """Runs the real guard script with the host's pytest on a passing and a skipping suite."""
    import subprocess
    import sys
    (tmp_path / "test_ok.py").write_text("def test_ok() -> None:\n    assert 1 + 1 == 2\n")
    (tmp_path / "test_skip.py").write_text("import pytest\n\n\n@pytest.mark.skip\ndef test_s() -> None:\n"
                                           "    assert False\n")
    for name, expect in (("test_ok.py", CheckStatus.PASSED), ("test_skip.py", CheckStatus.FAILED)):
        p = subprocess.run([sys.executable, "-c", pl._PYTEST_GUARD, NONCE, "-q", "-p", "no:cacheprovider",
                            str(tmp_path / name)], capture_output=True, text=True, cwd=tmp_path, check=False)
        res = CheckResult(name=CheckName.PYTEST.value,
                          status=CheckStatus.PASSED if p.returncode == 0 else CheckStatus.FAILED,
                          exit_code=p.returncode, stdout=p.stdout)
        assert pl.evaluate_pytest_guard(res, NONCE).status == expect, (name, p.stdout[-400:])
