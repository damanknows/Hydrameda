"""Self-test acceptance experiment (evaluation/self_test/): verdict rules, parsing, prompts, leakage,
resume after power-off, metrics, and a sandboxed known-wrong solution that weak tests accept."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_SHA256,
    HUMANEVAL_SHA256,
    canonical_code,
    load_problems,
    score_code,
)
from evaluation.self_test import experiment, metrics, parse, prompts, run, store
from evaluation.self_test.ollama_client import check_loopback
from evaluation.self_test.toy_problems import TOYS
from tests.test_humaneval_scorer import needs_sandbox

ROOT = Path(__file__).resolve().parent.parent
HE = ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"
HEP = ROOT / "benchmarks" / "official" / "humanevalplus" / "HumanEvalPlus-OriginFmt.jsonl.gz"
needs_data = pytest.mark.skipif(not (HE.exists() and HEP.exists()), reason="official datasets not present")


# --------------------------------------------------------------------------- verdict rules
def _tp(asserts: list[str], cut: bool = False) -> parse.TestsParse:
    return parse.TestsParse(asserts=asserts, cut_off=cut)


def test_verdict_rules() -> None:
    one = ["assert f(1) == 1"]
    assert parse.verdict(_tp(one), "PASS") == "ACCEPT"
    for st in ("FAIL", "TIMEOUT", "WRONG_INTERFACE"):
        assert parse.verdict(_tp(one), st) == "REJECT"
    assert parse.verdict(_tp([]), "PASS") == "NO_VERDICT"          # no valid assert
    assert parse.verdict(_tp(one, cut=True), "PASS") == "NO_VERDICT"  # cut off
    with pytest.raises(ValueError):
        parse.verdict(_tp(one), "SANDBOX_ERROR")  # infrastructure is never a verdict
    with pytest.raises(ValueError):
        parse.check_source([])


def test_solution_parse_model_failures() -> None:
    ok = parse.parse_solution("```python\ndef f(x):\n    return x\n```", "stop")
    assert ok.model_failure is None and ok.code.startswith("def f")
    assert parse.parse_solution("```python\ndef f(x):\n    return x\n```", "length").model_failure == "cut_off"
    assert str(parse.parse_solution("```python\ndef f(x)\n    return\n```", "stop").model_failure).startswith("syntax_error")
    assert parse.parse_solution("", "stop").model_failure is not None
    # An unclosed final block (the model ran out of words, not tokens) is still extracted.
    assert parse.extract_code("text\n```python\ndef g():\n    pass\n") == "def g():\n    pass\n"
    assert parse.candidate_module("from typing import List\n\ndef f():\n    '''d'''\n", "def f():\n    return 1\n").startswith(
        "from typing import List")


def test_assert_whitelist_blocks_escape_attempts() -> None:
    ok = ["assert f(1) == 2", "assert f([1, 2]) == [2, 1], 'msg'", "assert abs(f(0.1) - 0.2) < 1e-9",
          "assert f('a') is None", "assert sorted(f({1: 2})) == [1]", "assert not f(-1)",
          "assert isinstance(f(1), int)", "assert f(1)[0:2] == (1, 2)", "assert f(1, k=2) in (1, 2)"]
    for line in ok:
        assert parse.assert_problem(line, "f") is None, line
    bad = {
        "assert f(1).__class__": "Attribute", "assert f(__import__('os'))": "name", "assert f(globals())": "name",
        "assert f(eval('1'))": "name", "assert f(print('HE-RESULT x {}'))": "name", "assert f(2 ** 99999)": "Pow",
        "assert [f(i) for i in range(3)]": "ListComp", "assert (lambda: f(1))()": "call target",
        "assert g(1) == 1": "name", "assert 1 == 1": "does not call", "f(1) == 1": "not a single assert",
        "assert f(1); import os": "not a single assert", "assert f(x) == 1": "name", "assert f(1) ==": "syntax",
        "assert f(*[1])": "Starred", "assert f(y := 1)": "NamedExpr",
    }
    for line, why in bad.items():
        reason = parse.assert_problem(line, "f")
        assert reason is not None and why.lower() in reason.lower(), (line, reason)


def test_parse_tests_keeps_ten_single_line_asserts() -> None:
    reply = "```python\n# tests\nfrom m import f\n" + "".join(f"assert f({i}) == {i}\n" for i in range(14)) + \
            "assert f(1).real == 1\nassert (f(1) ==\n    1)\n```"
    t = parse.parse_tests(reply, "stop", "f")
    assert len(t.asserts) == 10 and t.asserts[0] == "assert f(0) == 0"
    assert t.other_lines == 2  # the import and the continuation line
    assert {why for _, why in t.invalid} >= {"disallowed Attribute", "syntax"}
    assert parse.parse_tests(reply, "length", "f").no_verdict
    assert parse.parse_tests("No tests, sorry.", "stop", "f").no_verdict
    assert parse.check_source(t.asserts).startswith("def check(candidate):\n    assert f(0) == 0\n")


# --------------------------------------------------------------------------- prompts and leakage
def test_a_and_b_prompts_differ_only_by_the_solution_block() -> None:
    p = TOYS["Toy/2"]
    sol = "def second_largest(nums):\n    return None\n"
    a = prompts.tests_prompt(p["prompt"], p["entry_point"])
    b = prompts.tests_prompt(p["prompt"], p["entry_point"], sol)
    block = prompts.SOLUTION_BLOCK.format(solution=sol)
    assert b == a + block and b.replace(block, "") == a and sol in b and sol not in a
    assert len(prompts.prompt_version()) == 16


class _Guarded(dict):  # type: ignore[type-arg]
    """A problem whose answer-key fields raise if a prompt builder touches them."""

    def __getitem__(self, k: str) -> Any:
        if k not in ("prompt", "entry_point", "task_id"):
            raise AssertionError(f"prompt builder read forbidden field {k!r}")
        return super().__getitem__(k)


@needs_data
def test_no_prompt_can_see_tests_solutions_or_scores() -> None:
    base = load_problems(HE, HUMANEVAL_SHA256)
    plus = load_problems(HEP, HUMANEVAL_PLUS_SHA256)
    assert len(base) == 164
    for tid, p in base.items():
        g = _Guarded(p)
        texts = [experiment.build_prompt(g, "solution"), experiment.build_prompt(g, "tests_a"),
                 experiment.build_prompt(g, "tests_b", "def x():\n    pass\n")]
        canon = p["canonical_solution"].strip()
        for t in texts:
            assert "def check(" not in t and "METADATA" not in t and "candidate(" not in t, tid
            assert "inputs = " not in t and "results = " not in t, tid
            assert p["test"].strip()[:120] not in t and plus[tid]["test"].strip()[:120] not in t, tid
            if len(canon) >= 40:  # short canonicals (e.g. `return a + b`) can occur in any text
                assert canon not in t, tid
    with pytest.raises(ValueError):
        experiment.build_prompt(base["HumanEval/0"], "tests_b")  # B always needs its own solution


def test_loopback_only() -> None:
    assert check_loopback("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    for bad in ("https://api.example.com", "http://10.0.0.2:11434", "http://127.0.0.1:11434/v1"):
        with pytest.raises(ValueError):
            check_loopback(bad)


# --------------------------------------------------------------------------- resume after power-off
class PowerOff(BaseException):
    """Escapes every `except Exception`, like the process dying mid-round."""


def _fake_chat(log: list[tuple[str, int]], die_after: int | None = None) -> experiment.Chat:
    def chat(prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        if die_after is not None and len(log) >= die_after:
            raise PowerOff()
        log.append((prompt[:60], opts["seed"]))
        ep = next((p["entry_point"] for p in TOYS.values() if p["entry_point"] in prompt), "f")
        reply = (f"```python\nassert {ep}('x') is not object\n```" if "Write tests" in prompt
                 else f"```python\ndef {ep}(*a):\n    return 1\n```")
        return {"reply": reply, "done_reason": "stop", "prompt_tokens": 10, "output_tokens": 5,
                "eval_s": 0.1, "prompt_eval_s": 0.1, "load_s": 0.0, "wall_s": 0.2, "model_reported": "fake"}
    return chat


def _fake_scorer(calls: list[str]) -> experiment.Scorer:
    def scorer(code: str, problem: dict[str, Any], *a: Any, **k: Any) -> Any:
        calls.append(problem["test"][:30])
        return SimpleNamespace(status="PASS", detail="", duration_s=0.0, calls=1)
    return scorer


def _args(out: Path, *extra: str) -> list[str]:
    return ["--out", str(out), "--toy", "--allow-dirty", "--allow-in-repo", "--score-parallel", "2", *extra]


def test_resume_after_power_off_redoes_only_missing_calls(tmp_path: Path) -> None:
    out = tmp_path / "run"
    log: list[tuple[str, int]] = []
    with pytest.raises(PowerOff):
        run.main(_args(out, "--rounds", "2"), chat=_fake_chat(log, die_after=7), scorer=_fake_scorer([]))
    first = list(log)
    saved = sorted(out.glob("gen/r1/*/*.json"))
    assert 0 < len(saved) <= 7 and not (out / "rounds" / "r1.json").exists()
    # A torn temp file and a truncated record (power-off during a write) must both be redone.
    (saved[0].parent / ".solution.json.123.tmp").write_text("{")
    victim = saved[-1]
    victim.write_text('{"round": 1, "task')
    log2: list[tuple[str, int]] = []
    assert run.main(_args(out, "--resume"), chat=_fake_chat(log2), scorer=_fake_scorer([])) == 0
    per_round = len(TOYS) * len(experiment.KINDS)
    assert len(first) - 1 + len(log2) == 2 * per_round  # every call once, plus the corrupted one again
    assert len(set(log2) & set(first)) <= 1             # only the corrupted record was regenerated
    for rnd in (1, 2):
        assert json.loads((out / "rounds" / f"r{rnd}.json").read_text())["calls_saved"] == per_round
        assert not experiment.round_complete(out, list(TOYS), rnd, "gen")
    # Seeds depend only on (round, task, kind) and are recorded.
    rec = store.read(store.gen_path(out, 2, "Toy/1", "tests_b"))
    assert rec and rec["seed"] == experiment.seed_for(2, "Toy/1", "tests_b") and rec["options"]["temperature"] == 0.7
    # Resume refuses a changed prompt template.
    man = json.loads((out / "manifest.json").read_text())
    man["prompt_version"] = "0" * 16
    store.write_atomic(out / "manifest.json", man)
    with pytest.raises(SystemExit, match="prompt templates changed"):
        run.main(_args(out, "--resume"), chat=_fake_chat([]), scorer=_fake_scorer([]))


def test_stop_only_at_round_end(tmp_path: Path) -> None:
    out = tmp_path / "run"
    log: list[tuple[str, int]] = []
    out.parent.mkdir(exist_ok=True)

    def chat(prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        (out / "STOP").touch()  # a stop request in the middle of round 1
        return _fake_chat(log)(prompt, opts)

    assert run.main(_args(out, "--rounds", "3"), chat=chat, scorer=_fake_scorer([])) == 0
    assert (out / "rounds" / "r1.json").exists() and not (out / "rounds" / "r2.json").exists()
    assert len(log) == len(TOYS) * len(experiment.KINDS)  # round 1 finished in full, round 2 never started


def test_run_dir_must_be_outside_repo() -> None:
    with pytest.raises(SystemExit, match="outside the repository"):
        run.main(["--out", str(ROOT / "nope"), "--toy"], chat=_fake_chat([]), scorer=_fake_scorer([]))


# --------------------------------------------------------------------------- metrics
def _u(tid: str, rnd: int, plus: str, a: str | None, b: str | None, a_c: str | None = "PASS",
       b_c: str | None = "PASS", mf: str | None = None) -> dict[str, Any]:
    return {"round": rnd, "task_id": tid, "model_failure": mf, "plus": plus, "base": plus,
            "A": a, "B": b, "A_canon": a_c, "B_canon": b_c, "A_asserts": 3, "B_asserts": 3}


def test_metrics_counts_gate_and_bootstrap() -> None:
    small = [_u("P/1", 1, "FAIL", "ACCEPT", "REJECT"), _u("P/2", 1, "FAIL", "REJECT", "REJECT"),
             _u("P/3", 1, "PASS", "REJECT", "ACCEPT"), _u("P/4", 1, "FAIL", "NO_VERDICT", "ACCEPT", b_c="FAIL"),
             _u("P/5", 1, "FAIL", None, None, mf="cut_off")]
    r = metrics.compute(small)
    a = r["grounds"]["plus"]["A"]
    assert r["model_failure"] == 1 and r["model_failure_reasons"] == {"cut_off": 1}
    assert a["wrong_verdicts"] == {"ACCEPT": 1, "NO_VERDICT": 1, "REJECT": 1}
    w = a["wrong_accept_rate"]
    assert (w["numerator"], w["denominator"], w["reportable"], w["rate"]) == (1, 2, False, None)  # counts only
    assert a["wrong_accept_rate_incl_no_verdict"]["denominator"] == 3
    b = r["grounds"]["plus"]["B"]
    assert b["wrong_accepts_split"] == {"tests_valid_missed_bug": 0, "tests_themselves_wrong": 1}
    assert r["grounds"]["plus"]["A"]["false_reject_rate"]["numerator"] == 1

    # 40 problems x 3 rounds: wrong solutions, A accepts every other problem, B accepts all.
    big = [_u(f"P/{p}", rnd, "FAIL", "ACCEPT" if p % 2 else "REJECT", "ACCEPT") for p in range(40) for rnd in (1, 2, 3)]
    r = metrics.compute(big)
    w = r["grounds"]["plus"]["A"]["wrong_accept_rate"]
    assert w["reportable"] and w["denominator"] == 120 and w["problems_in_denominator"] == 40 and w["rate"] == 0.5
    lo, hi = w["ci95"]
    assert lo < 0.5 < hi and hi - lo > 0.2  # clustered: 40 problems, not 120 independent samples
    assert metrics.compute(big)["grounds"]["plus"]["A"]["wrong_accept_rate"]["ci95"] == w["ci95"]  # fixed seed
    pr = r["grounds"]["plus"]["paired_A_vs_B"]
    assert pr["n"] == 120 and pr["only_b_accepts"] == 60 and pr["only_a_accepts"] == 0
    assert pr["difference_b_minus_a"] == 0.5 and pr["ci95"][0] > 0
    # 30 wrong solutions from only 10 problems: not reportable.
    narrow = [_u(f"P/{p}", rnd, "FAIL", "ACCEPT", "ACCEPT") for p in range(10) for rnd in (1, 2, 3)]
    assert not metrics.compute(narrow)["grounds"]["plus"]["A"]["wrong_accept_rate"]["reportable"]


def test_units_from_records_skips_incomplete_and_model_failures() -> None:
    def g(rnd: int, tid: str, kind: str, reply: str, dr: str = "stop") -> dict[str, Any]:
        return {"round": rnd, "task_id": tid, "kind": kind, "reply": reply, "done_reason": dr}
    gen = [g(1, "Toy/0", "solution", "```python\ndef count_vowels(s):\n    return 0\n```"),
           g(1, "Toy/0", "tests_a", "```python\nassert count_vowels('a') == 1\n```"),
           g(1, "Toy/0", "tests_b", "nothing"),
           g(1, "Toy/1", "solution", "```python\ndef clamp(", "length"),
           g(1, "Toy/1", "tests_a", "x"), g(1, "Toy/1", "tests_b", "x"),
           g(1, "Toy/2", "solution", "```python\ndef f(): pass\n```")]  # incomplete unit
    score = [{"round": 1, "task_id": "Toy/0", "job": j, "status": s}
             for j, s in (("sol_plus", "FAIL"), ("sol_base", "FAIL"), ("a_sol", "FAIL"), ("a_canon", "PASS"))]
    units = metrics.units_from_records(gen, score, {t: p["entry_point"] for t, p in TOYS.items()})
    assert [u["task_id"] for u in units] == ["Toy/0", "Toy/1"]
    assert (units[0]["A"], units[0]["B"], units[0]["plus"]) == ("REJECT", "NO_VERDICT", "FAIL")
    assert units[1]["model_failure"] == "cut_off" and units[1]["A"] is None


# --------------------------------------------------------------------------- real sandbox
IS_EVEN = {"task_id": "Toy/even", "entry_point": "is_even",
           "prompt": 'def is_even(n: int) -> bool:\n    """Return True if n is even."""\n',
           "canonical_solution": "    return n % 2 == 0\n",
           "test": "def check(candidate):\n    for n in range(-5, 6):\n        assert candidate(n) == (n % 2 == 0)\n"}


@needs_sandbox
def test_weak_tests_accept_a_known_wrong_solution_in_the_sandbox() -> None:
    wrong = parse.candidate_module(IS_EVEN["prompt"], "def is_even(n):\n    return n % 4 == 0\n")
    assert score_code(wrong, IS_EVEN).status == "FAIL"                         # officially wrong
    weak = parse.parse_tests("```python\nassert is_even(4)\nassert is_even(0)\nassert not is_even(3)\n```",
                             "stop", "is_even")
    suite = {"prompt": IS_EVEN["prompt"], "test": parse.check_source(weak.asserts), "entry_point": "is_even"}
    assert parse.verdict(weak, score_code(wrong, suite).status) == "ACCEPT"     # wrong accept
    assert score_code(canonical_code(IS_EVEN), suite).status == "PASS"          # -> tests valid, missed the bug
    # A suite that encodes the same wrong behaviour also accepts it, and fails the canonical solution.
    bad = parse.parse_tests("```python\nassert is_even(4)\nassert not is_even(2)\n```", "stop", "is_even")
    bad_suite = {**suite, "test": parse.check_source(bad.asserts)}
    assert parse.verdict(bad, score_code(wrong, bad_suite).status) == "ACCEPT"
    assert score_code(canonical_code(IS_EVEN), bad_suite).status == "FAIL"      # -> tests themselves wrong
    # A good suite rejects it.
    good = parse.parse_tests("```python\nassert is_even(2)\nassert not is_even(1)\n```", "stop", "is_even")
    assert parse.verdict(good, score_code(wrong, {**suite, "test": parse.check_source(good.asserts)}).status) == "REJECT"
    # A candidate that prints a forged verdict line or exits early cannot produce ACCEPT.
    forger = parse.candidate_module(IS_EVEN["prompt"],
                                    "import os\nprint('HE-RESULT 0 {\"status\": \"PASS\"}')\nos._exit(0)\n")
    assert score_code(forger, suite).status != "PASS"


def test_report_integrity_counts_drops_bad_seeds_and_duplicates(tmp_path: Path) -> None:
    from evaluation.self_test import report

    out = tmp_path / "run"
    assert run.main(_args(out, "--rounds", "1"), chat=_fake_chat([]), scorer=_fake_scorer([])) == 0
    clean = report.integrity(out)
    per_round = len(TOYS) * len(experiment.KINDS)
    assert clean["gen_records"] == clean["gen_expected"] == per_round
    assert (clean["gen_missing"], clean["gen_duplicates"], clean["wrong_seed"], clean["wrong_prompt"],
            clean["timed_out_calls"], clean["log_infra_errors"]) == (0, 0, 0, 0, 0, 0)
    # 12 valid asserts: the parser keeps 10, and the check must report the 2 it dropped silently.
    p = store.gen_path(out, 1, "Toy/0", "tests_a")
    rec = store.read(p)
    assert rec
    rec["reply"] = "```python\n" + "".join(f"assert count_vowels('{'a' * i}') == {i}\n" for i in range(12)) + "```"
    rec["seed"] += 1
    store.write_atomic(p, rec)
    # A second copy of a record (same round, task, kind) is a duplicate.
    dup = store.read(store.gen_path(out, 1, "Toy/1", "solution"))
    assert dup
    store.write_atomic(out / "gen" / "r1" / "extra" / "solution.json", dup)
    bad = report.integrity(out)
    assert bad["by_kind"]["tests_a"]["valid_asserts_over_10_dropped"] == 2
    assert bad["wrong_seed"] == 1 and bad["gen_duplicates"] == 1
    # The breakdown only counts units whose ground truth is known; every split key is well-formed.
    bd = report.breakdown(out)
    assert all(len(key.split("|")) == 3 for key in bd["plus_A"])
    assert bd["ground_truth_disagreements"] == []


def test_per_assert_analysis_counts_wrong_asserts_and_flags_mismatches(tmp_path: Path) -> None:
    from evaluation.self_test import asserts, report

    out = tmp_path / "run"
    assert run.main(_args(out, "--rounds", "1"), chat=_fake_chat([]), scorer=_fake_scorer([])) == 0
    # Toy/0 tests_a: 3 asserts, 1 marked wrong; Toy/1 tests_a: 3 asserts, 3 wrong.
    for tid, ep, bad in (("Toy/0", "count_vowels", 1), ("Toy/1", "clamp", 3)):
        p = store.gen_path(out, 1, tid, "tests_a")
        rec = store.read(p)
        assert rec
        rec["reply"] = "```python\n" + "".join(
            f"assert {ep}('{'BAD' if i < bad else 'ok'}{i}') == {i}\n" for i in range(3)) + "```"
        store.write_atomic(p, rec)
    # Suite-level canonical result for Toy/0 says PASS, which its wrong assert contradicts.
    store.write_atomic(store.score_path(out, 1, "Toy/0", "a_canon"),
                       {"round": 1, "task_id": "Toy/0", "job": "a_canon", "status": "PASS"})
    man, gen, score = report.load(out)

    def scorer(code: str, suite: dict[str, Any], *a: Any, **k: Any) -> Any:
        assert code == canonical_code(TOYS[next(t for t in TOYS if TOYS[t]["entry_point"] == suite["entry_point"])])
        return SimpleNamespace(status="FAIL" if "BAD" in suite["test"] else "PASS", detail="x")

    dest = tmp_path / "asserts"
    recs = asserts.run_per_assert(gen, {t: TOYS[t] for t in TOYS}, dest, workers=2, scorer=scorer)
    assert len(recs) == len(asserts.load(dest)) == sum(len(s["asserts"]) for s in asserts.suites(gen, report.entry_points(man)))
    # Resume keeps finished records: a scorer that would fail every call is never asked.
    asserts.run_per_assert(gen, {t: TOYS[t] for t in TOYS}, dest, workers=2,
                           scorer=lambda *a, **k: pytest.fail("rescored a saved assert"))
    s = asserts.summarize(metrics.units_from_records(gen, score, report.entry_points(man)), asserts.load(dest))
    assert s["A"]["asserts_wrong"] == 4
    assert s["A"]["wrong_asserts_per_suite"]["1"] == 1 and s["A"]["wrong_asserts_per_suite"]["3+"] == 1
    assert s["A"]["valid_without_their_single_wrong_assert"] == 1
    assert s["A"]["suite_vs_per_assert_mismatches"] == ["Toy/0 (suite PASS, wrong asserts 1)"]
    assert s["A"]["suites_without_suite_level_score"] == 1
    # Recheck: only the 4 failing asserts go to the second reference; here it passes the 'BAD0' ones.
    seen: list[str] = []

    def plus_scorer(code: str, suite: dict[str, Any], *a: Any, **k: Any) -> Any:
        seen.append(suite["test"])
        return SimpleNamespace(status="PASS" if "BAD0" in suite["test"] else "FAIL", detail="")

    rc = asserts.recheck_with_plus_canonical(asserts.load(dest), {t: TOYS[t] for t in TOYS}, dest, 2, plus_scorer)
    assert len(seen) == len(rc) == 4 and sum(r["plus_canonical_status"] == "PASS" for r in rc) == 2
    # Charts build from the same saved data and carry the per-suite numbers.
    from evaluation.self_test import charts

    data = charts.build(out, dest, tmp_path / "img")
    assert data["wrong_asserts_per_suite"]["A"] == [s["A"]["wrong_asserts_per_suite"][b] for b in ("0", "1", "2", "3+")]
    assert (tmp_path / "img" / "verdicts.svg").read_text().startswith("<svg")
    # Own-solution runs and the full HumanEval+ recheck feed `report.py exploratory`.
    sol_calls: list[str] = []

    def sol_scorer(code: str, suite: dict[str, Any], *a: Any, **k: Any) -> Any:
        sol_calls.append(code)
        return SimpleNamespace(status="FAIL" if "BAD1" in suite["test"] else "PASS", detail="")

    srecs = asserts.run_per_assert_vs_solution(gen, {t: TOYS[t] for t in TOYS}, dest, 2, sol_scorer)
    assert len(srecs) == len(recs) and all("def " in c for c in sol_calls)  # the model's code, not canonical
    asserts.recheck_with_plus_canonical(asserts.load(dest), {t: TOYS[t] for t in TOYS}, dest, 2, plus_scorer,
                                        only_failing=False, name="asserts_plus_canonical_all.jsonl.gz")
    exp = report.exploratory_all(out, dest)
    assert exp["label"].startswith("EXPLORATORY")
    assert set(exp["sensitivity"]) == {"main", "HumanEval/95 counted as wrong", "HumanEval/25 excluded",
                                       "assert validity by HumanEval+ reference"}


def test_audit_sample_is_seeded_and_probe_only_takes_whitelisted_asserts() -> None:
    from evaluation.self_test import asserts

    units = [{"task_id": f"HumanEval/{i}", "A_canon": "FAIL" if i % 2 else "PASS", "B_canon": "FAIL"}
             for i in range(60)]
    first = asserts.audit_sample(units, 15)
    assert first == asserts.audit_sample(units, 15) and len(first) == 30
    assert all(int(t.split("/")[1]) % 2 for t, k in first if k == "A")
    with pytest.raises(ValueError):
        asserts.probe_source("assert f(__import__('os')) == 1", "f")
    src = asserts.probe_source("assert f(2) == 3", "f")
    assert "repr(f(2))" in src and "AUDIT" in src


@needs_sandbox
def test_probe_reports_canonical_output_from_the_sandbox() -> None:
    from evaluation.self_test import asserts

    detail = asserts.probe(TOYS["Toy/0"], "assert count_vowels('Python3.8') == 2")
    assert "(\"count_vowels('Python3.8')\", '1')" in detail


# --------------------------------------------------------------------------- exploratory (post hoc)
def _xu(tid: str, plus: str, a: str, b: str) -> dict[str, Any]:
    return {"round": 1, "task_id": tid, "model_failure": None, "plus": plus, "base": plus, "A": a, "B": b,
            "A_canon": None, "B_canon": None, "A_asserts": 2, "B_asserts": 2}


def _recs(kind_field: str, table: dict[tuple[str, str], list[bool]]) -> list[dict[str, Any]]:
    return [{"round": 1, "task_id": t, "suite": k, "index": i, kind_field: "PASS" if ok else "FAIL"}
            for (t, k), oks in table.items() for i, ok in enumerate(oks)]


def test_exploratory_filtered_thresholds_and_broken_suite_rejections() -> None:
    from evaluation.self_test import exploratory as ex

    units = [_xu("P/1", "FAIL", "REJECT", "REJECT"),   # wrong; A broken but also fails a correct assert
             _xu("P/2", "FAIL", "REJECT", "ACCEPT"),   # wrong; A fails only its wrong assert
             _xu("P/3", "PASS", "REJECT", "ACCEPT")]   # correct; rejected only by a wrong assert
    canon = _recs("status", {("P/1", "A"): [False, True], ("P/1", "B"): [True, True],
                             ("P/2", "A"): [False, True], ("P/2", "B"): [True, True],
                             ("P/3", "A"): [False, True], ("P/3", "B"): [False, False]})
    sol = _recs("status", {("P/1", "A"): [False, False], ("P/1", "B"): [True, False],
                           ("P/2", "A"): [False, True], ("P/2", "B"): [True, True],
                           ("P/3", "A"): [False, True], ("P/3", "B"): [True, True]})
    v, s = ex.validity(canon), ex._index(sol)
    f = ex.filtered(units, v, s)
    assert f["A|wrong"] == {"ACCEPT": 1, "REJECT": 1} and f["A|correct"] == {"ACCEPT": 1}
    assert f["B|correct"] == {"NO_ASSERTS_LEFT": 1} and f["B|wrong"] == {"ACCEPT": 1, "REJECT": 1}
    br = ex.broken_suite_rejections(units, v, s)
    assert br["A"] == {"rejected_by_suite_failing_reference": 2, "also_fails_a_correct_assert": 1,
                       "fails_only_wrong_asserts": 1}
    th = {r["threshold"]: r for r in ex.thresholds(units, s)["A"]["rows"]}
    assert th[0.5]["wrong_accepted"] == 1 and th[0.5]["correct_rejected"] == 0
    assert th[1.0]["wrong_accepted"] == 0 and th[1.0]["correct_rejected"] == 1
    assert ex.consistency(units, s) == {"A": 0, "B": 0}
    assert ex.correct_accepted_by_broken(units, v) == [
        {"task_id": "P/3", "suite": "B", "plus": "PASS", "base": "PASS", "wrong_assert_indices": [0, 1]}]
    cl = ex.clustering(units, v)
    assert cl["wrong_asserts"] == 5 and cl["A_vs_B_suite_validity_same_problem"] == {
        "A_broken|B_broken": 1, "A_broken|B_valid": 2}
    # HumanEval+ validity: the second reference accepts P/1 A's first assert, so the suite becomes valid.
    plus = _recs("plus_canonical_status", {("P/1", "A"): [True, True], ("P/2", "A"): [False, True],
                                           ("P/3", "A"): [False, True], ("P/1", "B"): [True, True],
                                           ("P/2", "B"): [True, True], ("P/3", "B"): [False, False]})
    assert all(ex.validity(canon, plus)[(1, "P/1", "A")].values())


def test_labelling_sheet_has_no_labels_and_agreement_kappa(tmp_path: Path) -> None:
    from evaluation.self_test import labelling as lab

    assert lab.sides("assert f(2) == 3", "f") == ("f(2)", "3")
    assert lab.sides("assert f(2) != 3", "f") == ("f(2)", "!= 3")
    assert lab.sides("assert f(2)", "f") == ("f(2)", "a true value")
    with pytest.raises(ValueError):
        lab.sides("assert f(__import__('os'))", "f")
    fake = lambda code, suite, *a, **k: SimpleNamespace(detail="RuntimeError: VALUE 7")
    rows = lab.build_sheet([{"task_id": "Toy/0", "suite": "A", "first_wrong": "assert count_vowels('ab') == 3"}],
                           TOYS, fake)
    assert rows[0]["reference_output"] == "7" and rows[0]["expected_value"] == "3"
    assert rows[0]["label"] == "" and rows[0]["comment"] == "" and tuple(rows[0]) == lab.COLUMNS
    a = {"C1": "misread problem", "C2": "invalid input", "C3": "wrong expected value", "C4": ""}
    b = {"C1": "misread problem", "C2": "wrong expected value", "C3": "wrong expected value", "C4": "other"}
    r = lab.agreement(a, b)
    # po = 2/3; pe = (1*1 + 1*0 + 1*2)/9 = 1/3; kappa = (2/3 - 1/3) / (2/3) = 0.5
    assert r["cases_compared"] == 3 and r["unlabelled_in_either"] == 1 and r["cohens_kappa"] == 0.5
    assert r["percent_agreement"] == 66.7
    with pytest.raises(ValueError, match="unknown labels"):
        lab.agreement({"C1": "typo"}, {"C1": "other"})
    p1 = tmp_path / "s1.csv"
    lab.write_sheet(rows, p1)
    assert lab.read_labels(p1) == {"C01": ""}


def test_seed_prefix_gives_new_recorded_seeds_per_model(tmp_path: Path) -> None:
    """Amendment 2: --seed-prefix-model gives each model new seeds; the 3B rule is unchanged."""
    import hashlib

    from evaluation.self_test import report

    legacy = int.from_bytes(hashlib.sha256(b"1|HumanEval/0|solution").digest()[:4], "big") & 0x7FFFFFFF
    assert experiment.seed_for(1, "HumanEval/0", "solution") == legacy
    assert experiment.seed_for(1, "HumanEval/0", "solution", "qwen2.5-coder:7b") != legacy
    assert experiment.seed_for(1, "HumanEval/0", "solution", "qwen2.5-coder:7b") != experiment.seed_for(
        1, "HumanEval/0", "solution", "deepseek-coder:6.7b-instruct-q4_K_M")

    out = tmp_path / "run"
    log: list[tuple[str, int]] = []
    argv = _args(out, "--rounds", "1", "--model", "qwen2.5-coder:7b", "--seed-prefix-model")
    assert run.main(argv, chat=_fake_chat(log), scorer=_fake_scorer([])) == 0
    man = json.loads((out / "manifest.json").read_text())
    assert man["seed_prefix"] == "qwen2.5-coder:7b" and man["model"]["tag"] == "qwen2.5-coder:7b"
    assert man["seed_rule"].startswith("sha256(f'qwen2.5-coder:7b|{round}|")
    rec = store.read(store.gen_path(out, 1, "Toy/1", "tests_b"))
    assert rec and rec["seed"] == experiment.seed_for(1, "Toy/1", "tests_b", "qwen2.5-coder:7b")
    assert rec["seed"] != experiment.seed_for(1, "Toy/1", "tests_b")
    assert report.integrity(out)["wrong_seed"] == 0
    # Without the flag the manifest keeps the 3B rule.
    out2 = tmp_path / "run2"
    assert run.main(_args(out2, "--rounds", "1"), chat=_fake_chat([]), scorer=_fake_scorer([])) == 0
    assert json.loads((out2 / "manifest.json").read_text())["seed_prefix"] == ""


def test_memory_guard_amendment_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pause below 4 GiB available, or on >512 MiB swap growth with <6 GiB available. Heat unchanged."""
    from evaluation.self_test import guards

    gib = 1024 * 1024
    state = {"avail": 12 * gib, "swap": 0, "temp": 60.0}
    monkeypatch.setattr(guards, "meminfo", lambda: {"MemAvailable": state["avail"]})
    monkeypatch.setattr(guards, "swap_used_kib", lambda: state["swap"])
    monkeypatch.setattr(guards, "cpu_temps", lambda: (state["temp"], 100.0))
    g = guards.Guard(tmp_path, lambda m: None)
    assert g.reason() is None
    state["swap"] = 2 * gib                     # zram growth with plenty of RAM: no pause
    assert g.reason() is None
    state["avail"] = 5 * gib                    # swap grown and below 6 GiB: pause
    assert "swap grew" in (g.reason() or "")
    state["swap"] = 0                           # 5 GiB available, no swap growth: no pause
    assert g.reason() is None
    state["avail"] = 4 * gib - 1                # below 4 GiB: pause regardless of swap
    assert "low RAM" in (g.reason() or "")
    state["avail"], state["temp"] = 12 * gib, 90.0   # heat guard unchanged: within 10 C of critical
    assert "CPU at 90" in (g.reason() or "")
    state["temp"] = 89.0
    assert g.reason() is None
    (tmp_path / "PAUSE").touch()
    assert g.reason() == "PAUSE file present"


def test_long_pause_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evaluation.self_test import guards

    clock = {"t": 0.0}
    monkeypatch.setattr(guards.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(guards.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    msgs: list[str] = []
    g = guards.Guard(tmp_path, msgs.append)
    reasons = iter(["CPU at 95 C"] * (int(45 * 60 / guards.POLL_S) + 1) + [None])
    monkeypatch.setattr(g, "reason", lambda: next(reasons))
    g.wait()
    assert msgs[0] == "paused: CPU at 95 C" and msgs[-1] == "resumed"
    assert [m for m in msgs if m.startswith("still paused")] == [
        "still paused after 20 min: CPU at 95 C", "still paused after 40 min: CPU at 95 C"]


def test_planned_marks_b_counts_and_paired_difference() -> None:
    from evaluation.self_test import planned

    units, sol = [], {}
    for i in range(40):
        tid = f"P/{i}"
        wrong = i < 30
        units.append({"round": 1, "task_id": tid, "plus": "FAIL" if wrong else "PASS", "model_failure": None})
        # 10 asserts each; wrong solutions 0-9 fail exactly one (accepted at 90%, rejected at 100%)
        fails = 1 if i < 10 else (5 if wrong else 0)
        sol[(1, tid, "B")] = {j: j >= fails for j in range(10)}
    res = planned.marks_b(units, sol, "plus")
    assert res["mark_90"]["wrong_accept_rate"]["numerator"] == 10
    assert res["mark_100"]["wrong_accept_rate"]["numerator"] == 0
    assert res["paired_wrong_accept"]["n"] == 30
    assert res["paired_wrong_accept"]["difference_90_minus_100"] == round(10 / 30, 4)
    assert res["paired_wrong_accept"]["units_changed"] == 10
    assert res["mark_100"]["correct_reject_rate"]["denominator"] == 10


def _fake_scorer(code: str, suite: dict) -> object:
    """In-process stand-in for the sandbox: same verdict shape as the trusted runner."""
    from evaluation.humaneval_official import ScoreResult

    ns: dict = {}
    try:
        exec(code, ns)  # noqa: S102 - test fixtures only
    except BaseException as e:  # noqa: BLE001 - the real child catches BaseException too
        return ScoreResult(status="WRONG_INTERFACE", detail=f"import failed: {type(e).__name__}")
    fn = ns[suite["entry_point"]]

    def proxy(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"candidate raised {type(e).__name__}") from None
    tns: dict = {}
    exec(suite["test"], tns)  # noqa: S102
    try:
        tns["check"](proxy)
    except Exception as e:  # noqa: BLE001
        return ScoreResult(status="FAIL", detail=f"{type(e).__name__}: {str(e)[:300]}")
    return ScoreResult(status="PASS")


def test_crossmodel_inputs_ignore_expected_values() -> None:
    from evaluation.self_test import crossmodel as cm

    got = cm.inputs_of_assert("assert f(1, [2, 3], k='x') == 99 and f(-4) > f(f(0))", "f")
    assert ((1, [2, 3]), {"k": "x"}) in got and ((-4,), {}) in got and ((0,), {}) in got
    assert all(99 not in a for a, _ in got)  # the expected value is never an input
    assert cm.canon({"b": 1, "a": 2}) == cm.canon({"a": 2, "b": 1})
    assert cm.canon(1) != cm.canon(1.0) != cm.canon(True)


def test_crossmodel_probe_hashes_and_requeue() -> None:
    from evaluation.self_test import crossmodel as cm

    prob = {"prompt": "", "entry_point": "f"}
    inputs = [((i,), {}) for i in range(23)]
    toks, notes = cm.run_on_inputs("def f(x):\n    if x == 5:\n        raise ValueError\n    return x * 2\n",
                                   prob, inputs, _fake_scorer)
    assert len(toks) == 23 and toks[5] == "E" and notes == []
    assert toks[3].split("/")[0] == cm.h(cm.canon(6))
    toks, _ = cm.run_on_inputs("raise SystemExit\n", prob, inputs[:3], _fake_scorer)
    assert toks == ["E", "E", "E"]


def test_crossmodel_expected_values_and_verdict() -> None:
    from evaluation.self_test import crossmodel as cm

    v = {k: f"{k}{k}/{k}{k}" for k in "abcd"}
    outputs = {("J1", "T"): [dict(v)], ("J2", "T"): [dict(v), {**v, "d": "zz/zz"}]}
    ib = {"J1": {"a", "b"}, "J2": {"c", "d", "e"}}
    kept = cm.expected_values("T", ["J1", "J2"], ib, outputs)
    assert set(kept) == {"a", "b", "c"}  # d: judges disagree; e: nobody ran it
    assert cm.verdict(dict(v), kept) == "ACCEPT"
    assert cm.verdict({**v, "b": "E"}, kept) == "REJECT"
    assert cm.verdict(dict(v), {"a": "aa"}) == "NOT_SURE"
    one_judge_missing = {("J1", "T"): [dict(v)]}
    assert cm.expected_values("T", ["J1", "J2"], ib, one_judge_missing) == {}


def test_crossmodel_canon_ignores_dict_and_set_order_at_any_depth() -> None:
    from evaluation.self_test import crossmodel as cm

    a = {"x": 1, "y": [1, {"p": {3, 1, 2}, "q": frozenset({"b", "a"})}], 5: {"k": (1, 2)}}
    b = {5: {"k": (1, 2)}, "y": [1, {"q": frozenset({"a", "b"}), "p": {2, 3, 1}}], "x": 1}
    assert cm.canon(a) == cm.canon(b) and cm.h(cm.canon(a)) == cm.h(cm.canon(b))
    assert cm.canon({frozenset({1, 2}), frozenset({3})}) == cm.canon({frozenset({3}), frozenset({2, 1})})
    # order still matters for sequences, and container types are kept apart
    assert cm.canon([1, 2]) != cm.canon([2, 1])
    assert cm.canon((1, 2)) != cm.canon((2, 1))
    assert cm.canon([1, 2]) != cm.canon((1, 2))
    assert cm.canon({1, 2}) != cm.canon(frozenset({1, 2}))
    assert cm.canon([[1, 2], {"a": [3, 4]}]) != cm.canon([[1, 2], {"a": [4, 3]}])
    # separators inside strings cannot make different values collide
    assert cm.canon({"a": "b", "c": "d"}) != cm.canon({"a": "b', 'c': 'd"})
    assert cm.canon({"a,b"}) != cm.canon({"a", "b"})
    # the rounded form only relaxes floats
    assert cm.canon(0.1 + 0.2, True) == cm.canon(0.3, True) and cm.canon(0.1 + 0.2) != cm.canon(0.3)


def test_crossmodel_canon_stable_across_hash_seeds() -> None:
    import subprocess
    import sys

    code = ("import sys; sys.path.insert(0, '.')\n"
            "from evaluation.self_test import crossmodel as cm\n"
            "v = {'s': {f'w{i}' for i in range(60)}, 'f': frozenset(f'z{i}' for i in range(40)),"
            " 'n': [{f'k{i}': {f'v{i}', f'u{i}'} for i in range(20)}]}\n"
            "print(cm.h(cm.canon(v)), repr(v['s']))")
    outs = []
    for seed in ("0", "1", "2", "42", "12345"):
        env = {"PYTHONHASHSEED": seed, "PATH": "/usr/bin:/bin", "HYDRAMEDA_ROOT": "."}
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True)
        outs.append(r.stdout.split(" ", 1))
    assert len({o[0] for o in outs}) == 1  # same hash under every seed
    assert len({o[1] for o in outs}) > 1   # while plain set iteration order did change (test is meaningful)


def test_crossmodel_each_call_gets_a_fresh_input() -> None:
    import copy

    from evaluation.self_test import crossmodel as cm

    mutating = "def f(xs, d=None):\n    xs.append(0)\n    if d is not None:\n        d['seen'] = 1\n    return len(xs)\n"
    inputs = [(([1, 2],), {"d": {}}), (([1, 2],), {"d": {}}), (([1, 2, 3],), {})]
    before = copy.deepcopy(inputs)
    prob = {"prompt": "", "entry_point": "f"}
    # the fake scorer passes objects straight to the function (no runner copy): check()'s deepcopy alone
    toks, _ = cm.run_on_inputs(mutating, prob, inputs + inputs, _fake_scorer)
    assert toks[0] == toks[1] == toks[3] == toks[4] and toks[0].split("/")[0] == cm.h(cm.canon(3))
    assert toks[2].split("/")[0] == cm.h(cm.canon(4))
    assert inputs == before  # the host's inputs are never touched
    # another solution run afterwards sees the original inputs
    toks2, _ = cm.run_on_inputs("def f(xs, d=None):\n    return sum(xs)\n", prob, inputs, _fake_scorer)
    assert [t.split("/")[0] for t in toks2] == [cm.h(cm.canon(3)), cm.h(cm.canon(3)), cm.h(cm.canon(6))]


def test_trusted_runner_proxy_rebuilds_arguments_per_call(tmp_path: Path) -> None:
    from evaluation import humaneval_runner as hr

    cand = tmp_path / "candidate.py"
    cand.write_text("def f(xs):\n    xs.append(0)\n    return len(xs)\n", encoding="utf-8")
    arg = [1, 2]
    proxy = hr._Proxy("f", str(cand), 10.0, 20.0)
    try:
        assert [proxy(arg) for _ in range(3)] == [3, 3, 3]  # child gets a new list each call
    finally:
        proxy.close()
    assert arg == [1, 2]  # the caller's object is never shared with the child


def test_paired_models_reject_share_and_difference() -> None:
    from evaluation.self_test import paired_models as pm

    def u(t: str, rnd: int, plus: str, a: str) -> dict:
        return {"task_id": t, "round": rnd, "model_failure": False, "plus": plus, "A": a}

    x = [u("H/0", 1, "PASS", "REJECT"), u("H/1", 1, "PASS", "ACCEPT"), u("H/2", 1, "FAIL", "REJECT")]
    y = [u("H/0", 1, "PASS", "ACCEPT"), u("H/0", 2, "PASS", "REJECT"), u("H/1", 1, "PASS", "ACCEPT"),
         u("H/3", 1, "PASS", "REJECT")]
    px, py = pm.per_problem_reject_share(x, "A", "plus"), pm.per_problem_reject_share(y, "A", "plus")
    assert px == {"H/0": 1.0, "H/1": 0.0}
    assert py == {"H/0": 0.5, "H/1": 0.0, "H/3": 1.0}
    assert pm.per_problem_reject_share(y, "A", "plus", rnd=1)["H/0"] == 0.0
    r = pm.paired_difference(px, py, n_boot=200)
    assert r["problems"] == 2 and r["difference_y_minus_x"] == -0.25
    assert r["ci95"][0] <= -0.25 <= r["ci95"][1]


def test_crossmodel_inputs_json_handles_mixed_key_dicts() -> None:
    """inputs.json must not fail when an input is a dict with int and str keys."""
    import ast
    import json as _json

    from evaluation.self_test import crossmodel as cm
    union = {"H/0": {"k1": (({1: "a", "b": 2},), {}), "k2": ((3,), {"x": {2: 1, "y": 0}})}}
    by_model = {"m1": {"H/0": {"k1": None}}, "m2": {"H/0": {"k1": None, "k2": None}}}
    d = _json.loads(cm.inputs_json(union, by_model, ["H/0"]))
    assert ast.literal_eval(d["H/0"]["k1"][0]) == ({1: "a", "b": 2},)
    assert ast.literal_eval(d["H/0"]["k2"][1]) == {"x": {2: 1, "y": 0}}
    assert d["H/0"]["k1"][2] == ["m1", "m2"] and d["H/0"]["k2"][2] == ["m2"]
