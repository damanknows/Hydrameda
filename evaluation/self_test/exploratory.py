"""Exploratory analyses of round 1 (NOT pre-registered; added after the data and first results were seen).

Inputs, all saved data:
  units          metrics.units_from_records(...) of the run export
  canon          each assert alone vs the original HumanEval canonical   (asserts.jsonl.gz)
  sol            each assert alone vs the model's own solution            (asserts_solution.jsonl.gz)
  plus_canon     each assert alone vs the HumanEval+ canonical            (asserts_plus_canonical_all.jsonl.gz)

"Valid assert" = the assert alone passes the chosen reference solution. Filtering by validity uses the
official answer, so the filtered-suite numbers show what the model's tests could do with perfect
knowledge of which asserts are right. They are not a usable method.
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import Any

from evaluation.self_test import metrics

SUITES = ("A", "B")
THRESHOLDS = (0.5, 0.7, 0.8, 0.9, 1.0)
Key = tuple[int, str, str]  # (round, task_id, suite)


def _index(recs: list[dict[str, Any]], field: str = "status") -> dict[Key, dict[int, bool]]:
    out: dict[Key, dict[int, bool]] = {}
    for r in recs:
        out.setdefault((r["round"], r["task_id"], r["suite"]), {})[r["index"]] = r[field] == "PASS"
    return out


def validity(canon: list[dict[str, Any]], plus_canon: list[dict[str, Any]] | None = None) -> dict[Key, dict[int, bool]]:
    """Per-assert validity: against the original reference, or (plus_canon given) the HumanEval+ one."""
    if plus_canon is None:
        return _index(canon)
    return _index(plus_canon, "plus_canonical_status")


def filtered(units: list[dict[str, Any]], valid: dict[Key, dict[int, bool]], sol: dict[Key, dict[int, bool]],
             ground: str = "plus") -> dict[str, dict[str, int]]:
    """Suites reduced to their valid asserts, rescored on the solution: ACCEPT / REJECT / NO_ASSERTS_LEFT."""
    out: dict[str, Counter[str]] = {}
    for u in units:
        t = metrics.truth(u, ground)
        if t is None:
            continue
        for k in SUITES:
            key = (u["round"], u["task_id"], k)
            if key not in valid:
                continue  # suite had no verdict (no valid-syntax assert at all)
            kept = [i for i, ok in valid[key].items() if ok]
            v = "NO_ASSERTS_LEFT" if not kept else ("ACCEPT" if all(sol[key][i] for i in kept) else "REJECT")
            out.setdefault(f"{k}|{t}", Counter())[v] += 1
    return {k: dict(sorted(c.items())) for k, c in sorted(out.items())}


def broken_suite_rejections(units: list[dict[str, Any]], valid: dict[Key, dict[int, bool]],
                            sol: dict[Key, dict[int, bool]], ground: str = "plus") -> dict[str, dict[str, int]]:
    """Wrong solutions REJECTED by a suite that fails the reference: does the solution also fail at least
    one assert that the reference passes (a correct assert)?"""
    out: dict[str, dict[str, int]] = {}
    for k in SUITES:
        c = Counter[str]()
        for u in units:
            key = (u["round"], u["task_id"], k)
            if metrics.truth(u, ground) != "wrong" or u[k] != "REJECT" or key not in valid:
                continue
            if all(valid[key].values()):
                continue  # suite passes the reference
            c["rejected_by_suite_failing_reference"] += 1
            if any(ok and not sol[key][i] for i, ok in valid[key].items()):
                c["also_fails_a_correct_assert"] += 1
            elif not any(valid[key].values()):
                c["suite_has_no_correct_assert"] += 1
            else:
                c["fails_only_wrong_asserts"] += 1
        out[k] = dict(c)
    return out


def thresholds(units: list[dict[str, Any]], sol: dict[Key, dict[int, bool]], ground: str = "plus",
               ts: tuple[float, ...] = THRESHOLDS) -> dict[str, dict[str, Any]]:
    """Accept when at least t of the suite's kept asserts pass on the solution (all asserts, unfiltered).
    Reports counts; no threshold is singled out (it would be chosen on the same data)."""
    out: dict[str, dict[str, Any]] = {}
    for k in SUITES:
        rows = []
        for t in ts:
            wa = wn = cr = cn = 0
            for u in units:
                truth = metrics.truth(u, ground)
                key = (u["round"], u["task_id"], k)
                if truth is None or key not in sol:
                    continue
                vals = list(sol[key].values())
                accept = sum(vals) >= t * len(vals) - 1e-9
                if truth == "wrong":
                    wn += 1
                    wa += accept
                else:
                    cn += 1
                    cr += not accept
            rows.append({"threshold": t, "wrong_accepted": wa, "wrong": wn, "correct_rejected": cr, "correct": cn})
        out[k] = {"rows": rows}
    return out


def consistency(units: list[dict[str, Any]], sol: dict[Key, dict[int, bool]]) -> dict[str, int]:
    """Suite verdict (whole suite on the solution) vs all-asserts-pass computed per assert."""
    bad = Counter[str]()
    for u in units:
        for k in SUITES:
            key = (u["round"], u["task_id"], k)
            if key in sol and u[k] in ("ACCEPT", "REJECT"):
                bad[k] += (u[k] == "ACCEPT") != all(sol[key].values())
    return {k: bad.get(k, 0) for k in SUITES}


def _summary(units: list[dict[str, Any]], valid: dict[Key, dict[int, bool]],
             sol: dict[Key, dict[int, bool]]) -> dict[str, Any]:
    m = metrics.compute(units)["grounds"]["plus"]
    f = filtered(units, valid, sol)
    row: dict[str, Any] = {"wrong": m["solutions"].get("wrong", 0), "correct": m["solutions"].get("correct", 0)}
    for k in SUITES:
        wa, fr = m[k]["wrong_accept_rate"], m[k]["false_reject_rate"]
        missed = tests_wrong = valid_suites = 0
        for u in units:
            key = (u["round"], u["task_id"], k)
            if key not in valid:
                continue
            ok = all(valid[key].values())
            valid_suites += ok
            if metrics.truth(u, "plus") == "wrong" and u[k] == "ACCEPT":
                missed += ok
                tests_wrong += not ok
        row[k] = {"wrong_accept": [wa["numerator"], wa["denominator"], wa["rate"], wa["ci95"]],
                  "false_reject": [fr["numerator"], fr["denominator"], fr["rate"], fr["ci95"]],
                  "valid_suites": valid_suites, "wrong_accepts_missed_bug": missed,
                  "wrong_accepts_tests_wrong": tests_wrong,
                  "filtered_wrong_accepted": f.get(f"{k}|wrong", {}).get("ACCEPT", 0),
                  "filtered_correct_rejected": f.get(f"{k}|correct", {}).get("REJECT", 0)}
    return row


def sensitivity(units: list[dict[str, Any]], canon: list[dict[str, Any]], sol: list[dict[str, Any]],
                plus_canon: list[dict[str, Any]]) -> dict[str, Any]:
    """Main result vs three variations (HumanEval+ ground truth throughout)."""
    v_base, v_plus, s = validity(canon), validity(canon, plus_canon), _index(sol)
    u95 = copy.deepcopy(units)
    for u in u95:
        if u["task_id"] == "HumanEval/95":
            u["plus"] = "FAIL"  # it fails the original HumanEval with a real crash
    u25 = [u for u in units if u["task_id"] != "HumanEval/25"]
    return {"main": _summary(units, v_base, s),
            "HumanEval/95 counted as wrong": _summary(u95, v_base, s),
            "HumanEval/25 excluded": _summary(u25, v_base, s),
            "assert validity by HumanEval+ reference": _summary(units, v_plus, s)}


def clustering(units: list[dict[str, Any]], valid: dict[Key, dict[int, bool]]) -> dict[str, Any]:
    """How wrong asserts are spread over problems, and whether A and B break on the same problems."""
    per_problem: dict[str, dict[str, int]] = {}
    for (rnd, tid, k), v in valid.items():
        per_problem.setdefault(tid, {"A": 0, "B": 0})[k] = sum(not ok for ok in v.values())
    totals = sorted((p["A"] + p["B"] for p in per_problem.values()), reverse=True)
    all_wrong = sum(totals)
    both = Counter[str]()
    for tid, p in per_problem.items():
        a = "A_broken" if p["A"] else "A_valid"
        b = "B_broken" if p["B"] else "B_valid"
        if (1, tid, "A") in valid and (1, tid, "B") in valid:
            both[f"{a}|{b}"] += 1
    n = len(totals)
    top_share = {f"top_{q}%_problems": round(sum(totals[: max(1, n * q // 100)]) / all_wrong, 3)
                 for q in (10, 25, 50)} if all_wrong else {}
    return {"problems": n, "wrong_asserts": all_wrong,
            "problems_by_wrong_asserts_A_plus_B": dict(sorted(Counter(
                "0" if x == 0 else "1-2" if x <= 2 else "3-5" if x <= 5 else "6-10" if x <= 10 else "11+"
                for x in totals).items())),
            "share_of_wrong_asserts_in": top_share,
            "A_vs_B_suite_validity_same_problem": dict(sorted(both.items()))}


def correct_accepted_by_broken(units: list[dict[str, Any]], valid: dict[Key, dict[int, bool]]) -> list[dict[str, Any]]:
    """Officially correct solutions ACCEPTED by a suite that fails the reference."""
    out = []
    for u in units:
        for k in SUITES:
            key = (u["round"], u["task_id"], k)
            if (metrics.truth(u, "plus") == "correct" and u[k] == "ACCEPT" and key in valid
                    and not all(valid[key].values())):
                out.append({"task_id": u["task_id"], "suite": k, "plus": u["plus"], "base": u["base"],
                            "wrong_assert_indices": [i for i, ok in valid[key].items() if not ok]})
    return out
