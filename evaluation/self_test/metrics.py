"""Metrics for the self-test acceptance experiment (protocol sections 6-8). Pure functions over unit rows.

A unit is one (round, problem) with its solution status, both ground truths, both test verdicts and both
canonical-run results. Units are built from saved records only (see units_from_records).
"""
from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from typing import Any

from evaluation.self_test import parse

WRONG = ("FAIL", "TIMEOUT", "WRONG_INTERFACE")
MIN_DEN, MIN_PROBLEMS = 30, 20
BOOT_N, BOOT_SEED = 10_000, 20261227


def units_from_records(gen: Iterable[dict[str, Any]], score: Iterable[dict[str, Any]],
                       entry_points: dict[str, str]) -> list[dict[str, Any]]:
    g: dict[tuple[int, str], dict[str, dict[str, Any]]] = {}
    for r in gen:
        g.setdefault((r["round"], r["task_id"]), {})[r["kind"]] = r
    s: dict[tuple[int, str], dict[str, str]] = {}
    for r in score:
        s.setdefault((r["round"], r["task_id"]), {})[r["job"]] = r["status"]
    units = []
    for (rnd, tid), calls in sorted(g.items(), key=lambda kv: (kv[0][0], int(kv[0][1].split("/")[1]))):
        if set(calls) != {"solution", "tests_a", "tests_b"}:
            continue  # incomplete unit (run stopped mid-round): not counted
        sol = parse.parse_solution(calls["solution"]["reply"], calls["solution"]["done_reason"])
        sc = s.get((rnd, tid), {})
        u: dict[str, Any] = {"round": rnd, "task_id": tid, "model_failure": sol.model_failure,
                             "plus": sc.get("sol_plus"), "base": sc.get("sol_base")}
        for kind, k in (("tests_a", "A"), ("tests_b", "B")):
            t = parse.parse_tests(calls[kind]["reply"], calls[kind]["done_reason"], entry_points[tid])
            u[f"{k}_asserts"] = len(t.asserts)
            if sol.model_failure:
                u[k] = None
            elif t.no_verdict:
                u[k] = "NO_VERDICT"
            else:
                st = sc.get(f"{k.lower()}_sol")
                u[k] = parse.verdict(t, st) if st else None
            u[f"{k}_canon"] = sc.get(f"{k.lower()}_canon")
        units.append(u)
    return units


def truth(u: dict[str, Any], ground: str) -> str | None:
    st = u.get(ground)
    if u["model_failure"] or st is None:
        return None
    return "correct" if st == "PASS" else "wrong" if st in WRONG else None


def _ratio_stats(units: list[dict[str, Any]], num: Callable[[dict[str, Any]], bool],
                 den: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    """Counts, gate, point estimate and problem-cluster bootstrap interval for sum(num)/sum(den)."""
    problems = sorted({u["task_id"] for u in units})
    per = {p: [0, 0] for p in problems}
    for u in units:
        if den(u):
            per[u["task_id"]][1] += 1
            if num(u):
                per[u["task_id"]][0] += 1
    n = sum(v[0] for v in per.values())
    d = sum(v[1] for v in per.values())
    probs = sum(1 for v in per.values() if v[1] > 0)
    out: dict[str, Any] = {"numerator": n, "denominator": d, "problems_in_denominator": probs,
                           "reportable": d >= MIN_DEN and probs >= MIN_PROBLEMS, "rate": None, "ci95": None}
    if out["reportable"]:
        out["rate"] = round(n / d, 4)
        out["ci95"] = bootstrap([per[p] for p in problems])
    return out


def bootstrap(clusters: list[list[int]], n: int = BOOT_N, seed: int = BOOT_SEED) -> list[float] | None:
    """Percentile 95% interval of sum(num)/sum(den), resampling whole problems with replacement."""
    rng = random.Random(seed)
    k = len(clusters)
    vals = []
    for _ in range(n):
        sn = sd = 0
        for _ in range(k):
            c = clusters[rng.randrange(k)]
            sn += c[0]
            sd += c[1]
        if sd:
            vals.append(sn / sd)
    if not vals:
        return None
    vals.sort()
    return [round(vals[int(0.025 * (len(vals) - 1))], 4), round(vals[int(0.975 * (len(vals) - 1))], 4)]


def paired(units: list[dict[str, Any]], ground: str) -> dict[str, Any]:
    """Officially wrong solutions with an ACCEPT/REJECT verdict from both A and B (same solutions)."""
    rows = [u for u in units if truth(u, ground) == "wrong"
            and u["A"] in ("ACCEPT", "REJECT") and u["B"] in ("ACCEPT", "REJECT")]
    problems = sorted({u["task_id"] for u in units})
    per = {p: [0, 0, 0] for p in problems}  # accepts by A, accepts by B, n
    for u in rows:
        c = per[u["task_id"]]
        c[0] += u["A"] == "ACCEPT"
        c[1] += u["B"] == "ACCEPT"
        c[2] += 1
    n = len(rows)
    probs = sum(1 for v in per.values() if v[2])
    out: dict[str, Any] = {
        "n": n, "problems": probs,
        "both_accept": sum(u["A"] == u["B"] == "ACCEPT" for u in rows),
        "both_reject": sum(u["A"] == u["B"] == "REJECT" for u in rows),
        "only_a_accepts": sum(u["A"] == "ACCEPT" and u["B"] == "REJECT" for u in rows),
        "only_b_accepts": sum(u["B"] == "ACCEPT" and u["A"] == "REJECT" for u in rows),
        "reportable": n >= MIN_DEN and probs >= MIN_PROBLEMS, "difference_b_minus_a": None, "ci95": None,
    }
    if out["reportable"]:
        out["difference_b_minus_a"] = round((out["only_b_accepts"] - out["only_a_accepts"]) / n, 4)
        rng = random.Random(BOOT_SEED)
        cl = [per[p] for p in problems]
        vals = []
        for _ in range(BOOT_N):
            a = b = m = 0
            for _ in range(len(cl)):
                c = cl[rng.randrange(len(cl))]
                a += c[0]
                b += c[1]
                m += c[2]
            if m:
                vals.append((b - a) / m)
        vals.sort()
        out["ci95"] = [round(vals[int(0.025 * (len(vals) - 1))], 4), round(vals[int(0.975 * (len(vals) - 1))], 4)]
    return out


def compute(units: list[dict[str, Any]]) -> dict[str, Any]:
    res: dict[str, Any] = {
        "units": len(units), "problems": len({u["task_id"] for u in units}),
        "rounds": sorted({u["round"] for u in units}),
        "model_failure": sum(1 for u in units if u["model_failure"]),
        "model_failure_reasons": _count(u["model_failure"].split(":")[0] for u in units if u["model_failure"]),
        "grounds": {},
    }
    for ground in ("plus", "base"):
        gres: dict[str, Any] = {
            "solutions": _count(truth(u, ground) or "unscored" for u in units if not u["model_failure"])}
        for k in ("A", "B"):
            gres[k] = _suite_metrics(units, ground, k)
        gres["paired_A_vs_B"] = paired(units, ground)
        res["grounds"][ground] = gres
    return res


def _suite_metrics(units: list[dict[str, Any]], ground: str, k: str) -> dict[str, Any]:
    def is_wrong(u: dict[str, Any]) -> bool:
        return truth(u, ground) == "wrong"

    def is_correct(u: dict[str, Any]) -> bool:
        return truth(u, ground) == "correct"

    def accepted(u: dict[str, Any]) -> bool:
        return bool(u[k] == "ACCEPT")

    def rejected(u: dict[str, Any]) -> bool:
        return bool(u[k] == "REJECT")

    def has_verdict(u: dict[str, Any]) -> bool:
        return u[k] in ("ACCEPT", "REJECT")

    wrong = [u for u in units if is_wrong(u)]
    correct = [u for u in units if is_correct(u)]
    return {
        "wrong_verdicts": _count(u[k] or "unscored" for u in wrong),
        "correct_verdicts": _count(u[k] or "unscored" for u in correct),
        "wrong_accept_rate": _ratio_stats(units, accepted, lambda u: is_wrong(u) and has_verdict(u)),
        "wrong_accept_rate_incl_no_verdict": _ratio_stats(
            units, accepted, lambda u: is_wrong(u) and (has_verdict(u) or u[k] == "NO_VERDICT")),
        "false_reject_rate": _ratio_stats(units, rejected, lambda u: is_correct(u) and has_verdict(u)),
        "wrong_share_of_accepted": _ratio_stats(units, is_wrong,
                                                lambda u: accepted(u) and truth(u, ground) is not None),
        "wrong_accepts_split": {
            "tests_valid_missed_bug": sum(1 for u in wrong if accepted(u) and u[f"{k}_canon"] == "PASS"),
            "tests_themselves_wrong": sum(1 for u in wrong if accepted(u) and u[f"{k}_canon"] not in (None, "PASS")),
        },
        "suite_valid_on_canonical": _count(u[f"{k}_canon"] or "not_run" for u in units if not u["model_failure"]),
    }


def _count(it: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items()))
