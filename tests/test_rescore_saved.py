"""Unit tests for evaluation/rescore_saved.py (no Docker, no model calls)."""
from __future__ import annotations

from datetime import datetime

import pytest

from evaluation import rescore_saved as rs


def _row(hyd: bool, official: str) -> dict:
    return {"hydrameda_passed": hyd, "official_status": official}


def test_confusion_counts_and_rates() -> None:
    rows = [_row(True, "PASS"), _row(True, "FAIL"), _row(True, "WRONG_INTERFACE"),
            _row(False, "PASS"), _row(False, "FAIL"), _row(False, "MISSING_CODE"), _row(True, "SANDBOX_ERROR")]
    c = rs.confusion(rows)
    assert (c["tp_both_pass"], c["fp_hydrameda_pass_official_fail"],
            c["fn_hydrameda_fail_official_pass"], c["tn_both_fail"]) == (1, 2, 1, 1)
    assert c["graded"] == 5  # MISSING_CODE and SANDBOX_ERROR are never graded
    assert c["false_accept_rate_FP_over_official_fail"] == "2/3 (66.7%)"
    assert c["false_reject_rate_FN_over_official_pass"] == "1/2 (50.0%)"
    assert c["accepted_but_wrong_FP_over_hydrameda_pass"] == "2/3 (66.7%)"


def test_confusion_reports_undefined_rates() -> None:
    c = rs.confusion([_row(True, "PASS")])
    assert c["false_accept_rate_FP_over_official_fail"] == "0/0 (n/a)"


def test_run_window() -> None:
    start, end = rs._run_window({"summary": {"timestamp": "2026-11-12 19:59:02"}, "tasks": []})
    assert start == datetime(2026, 11, 12, 7, 59, 2) and end == datetime(2026, 11, 12, 20, 4, 2)


def test_saved_commit_outside_window_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    class R:
        def __init__(self, rc: int, out: str = "") -> None:
            self.returncode, self.stdout = rc, out

    def fake_git(*args: str):
        if args[0] == "rev-parse":
            return R(0)
        return R(0, "abc1234def|2026-11-03 13:45:02 +0530|feat(bench-humaneval-002): verified autonomous build")

    monkeypatch.setattr(rs, "_git", fake_git)
    window = (datetime(2026, 11, 12, 7, 0), datetime(2026, 11, 12, 20, 0))
    sha, why = rs.saved_task_commit("bench-humaneval-002", window)
    assert sha is None and "outside this run's window" in why


def test_saved_commit_must_be_task_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    class R:
        def __init__(self, rc: int, out: str = "") -> None:
            self.returncode, self.stdout = rc, out

    monkeypatch.setattr(rs, "_git", lambda *a: R(0) if a[0] == "rev-parse"
                        else R(0, "958f9c5aaaa|2026-11-04 09:00:00 +0530|Initial root commit"))
    sha, why = rs.saved_task_commit("sec-cwe-022-codeql-2",
                                    (datetime(2026, 11, 4, 0, 0), datetime(2026, 11, 5, 0, 0)))
    assert sha is None and "not a task commit" in why


def test_official_id_mapping() -> None:
    problems = {"HumanEval/0": {"entry_point": "has_close_elements"},
                "HumanEval/1": {"entry_point": "separate_paren_groups"}}
    assert rs.official_id_for({"task_id": "he-humaneval-7"}, problems) == "HumanEval/7"
    assert rs.official_id_for({"task_id": "bench-humaneval-002",
                               "prompt": "typed function separate_paren_groups(paren_string: str)"}, problems) == "HumanEval/1"
    assert rs.official_id_for({"task_id": "x", "prompt": "no function here"}, problems) is None


def test_refuses_to_write_next_to_original_results(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["rescore_saved", "--out", str(rs.ROOT / "benchmarks" / "archive")])
    assert rs.main() == 2
