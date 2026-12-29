"""Amendment 2 planned analyses for the new models (Qwen 7B, DeepSeek), from saved data only.

  python evaluation/self_test/planned.py RUN ASSERTS_DIR

* Planned test, tests B only: 90% vs 100% pass mark, both from the per-assert-vs-own-solution data
  (`asserts_solution.jsonl.gz`), with the paired difference (90% minus 100%) and problem-cluster bootstrap
  intervals (10,000 resamples, seed 20261227, all rounds of a problem kept together).
* Secondary: share of wrong asserts (fail the original canonical solution when run alone), share of broken
  suites (at least one wrong assert), and filtered suites (wrong asserts removed using the canonical).
  Filtered suites use the official answer; they are not a usable method.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.self_test import exploratory as ex
from evaluation.self_test import metrics

MARKS = (0.9, 1.0)


def _accept(vals: list[bool], mark: float) -> bool:
    return sum(vals) >= mark * len(vals) - 1e-9


def _paired_diff(units: list[dict[str, Any]], sol: dict[ex.Key, dict[int, bool]], truth_value: str,
                 outcome: Any, ground: str, suite: str) -> dict[str, Any]:
    """Rate at 90% minus rate at 100% over the same units; `outcome(accepted)` is the counted event."""
    per: dict[str, list[int]] = {}
    for u in units:
        key = (u["round"], u["task_id"], suite)
        if metrics.truth(u, ground) != truth_value or key not in sol:
            continue
        vals = list(sol[key].values())
        a90, a100 = outcome(_accept(vals, 0.9)), outcome(_accept(vals, 1.0))
        p = per.setdefault(u["task_id"], [0, 0])
        p[0] += int(a90) - int(a100)
        p[1] += 1
    n = sum(v[1] for v in per.values())
    out: dict[str, Any] = {"n": n, "problems": len(per), "units_changed": sum(abs(v[0]) for v in per.values()),
                           "reportable": n >= metrics.MIN_DEN and len(per) >= metrics.MIN_PROBLEMS,
                           "difference_90_minus_100": None, "ci95": None}
    if out["reportable"]:
        out["difference_90_minus_100"] = round(sum(v[0] for v in per.values()) / n, 4)
        clusters = list(per.values())
        rng = random.Random(metrics.BOOT_SEED)
        vals_b = []
        for _ in range(metrics.BOOT_N):
            num = den = 0
            for _ in clusters:
                c = clusters[rng.randrange(len(clusters))]
                num += c[0]
                den += c[1]
            vals_b.append(num / den if den else 0.0)
        vals_b.sort()
        out["ci95"] = [round(vals_b[int(0.025 * (len(vals_b) - 1))], 4), round(vals_b[int(0.975 * (len(vals_b) - 1))], 4)]
    return out


def marks_b(units: list[dict[str, Any]], sol: dict[ex.Key, dict[int, bool]], ground: str = "plus",
            suite: str = "B") -> dict[str, Any]:
    out: dict[str, Any] = {"suite": suite, "ground": ground}
    for m in MARKS:
        def has(u: dict[str, Any]) -> bool:
            return (u["round"], u["task_id"], suite) in sol

        def acc(u: dict[str, Any], m: float = m) -> bool:
            return _accept(list(sol[(u["round"], u["task_id"], suite)].values()), m)
        out[f"mark_{int(m * 100)}"] = {
            "wrong_accept_rate": metrics._ratio_stats(
                units, lambda u: has(u) and acc(u), lambda u: has(u) and metrics.truth(u, ground) == "wrong"),
            "correct_reject_rate": metrics._ratio_stats(
                units, lambda u: has(u) and not acc(u), lambda u: has(u) and metrics.truth(u, ground) == "correct"),
        }
    out["paired_wrong_accept"] = _paired_diff(units, sol, "wrong", lambda a: a, ground, suite)
    out["paired_correct_reject"] = _paired_diff(units, sol, "correct", lambda a: not a, ground, suite)
    return out


def secondary(units: list[dict[str, Any]], canon: list[dict[str, Any]], sol: dict[ex.Key, dict[int, bool]],
              ground: str = "plus") -> dict[str, Any]:
    valid = ex.validity(canon)
    out: dict[str, Any] = {}
    for k in ex.SUITES:
        rs = [r for r in canon if r["suite"] == k]
        suites = {(r["round"], r["task_id"]) for r in rs}
        broken = {(r["round"], r["task_id"]) for r in rs if r["status"] != "PASS"}
        out[k] = {"asserts": len(rs), "wrong_asserts": sum(r["status"] != "PASS" for r in rs),
                  "suites": len(suites), "broken_suites": len(broken)}
    out["filtered_suites"] = ex.filtered(units, valid, sol, ground)
    return out


def main(argv: list[str]) -> int:
    from evaluation.self_test import asserts, report
    run, adir = Path(argv[0]), Path(argv[1])
    man, gen, score = report.load(run)
    units = metrics.units_from_records(gen, score, report.entry_points(man))
    canon = asserts.load(adir)
    sol = ex._index(asserts.load_named(adir, "asserts_solution.jsonl.gz"))
    print(json.dumps({"planned_B_90_vs_100": {g: marks_b(units, sol, g) for g in ("plus", "base")},
                      "secondary": {g: secondary(units, canon, sol, g) for g in ("plus", "base")}}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
