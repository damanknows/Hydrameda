"""Exploratory per-assert analysis (not pre-registered; added after round 1, see docs/SELF_TEST_REPORT.md).

Every kept assert of every A and B suite is run ON ITS OWN against the official canonical solution, in
the same trusted no-network sandbox and with the same default limits as the suite-level `*_canon` jobs.
The saved run data is only read. Results go to a separate directory:

    DEST/asserts.jsonl.gz   one record per (round, task, suite, assert index)
    DEST/manifest.json      source, code commit, limits

`probe()` shows what the canonical solution returns for the calls inside one assert. It too runs in the
sandbox: a trusted check() evaluates the assert's (whitelisted) sub-expressions and raises their reprs,
which the runner reports in `detail`. It is used for the audit table only and never for a verdict.
"""
from __future__ import annotations

import ast
import gzip
import json
import random
import subprocess
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from evaluation.humaneval_official import canonical_code, score_code
from evaluation.self_test import metrics, parse, store

Scorer = Callable[..., Any]
SUITES = (("tests_a", "A"), ("tests_b", "B"))
AUDIT_SEED = 20261228


def suites(gen: list[dict[str, Any]], entry_points: dict[str, str]) -> list[dict[str, Any]]:
    """Every A/B suite that has a verdict (the ones that were scored), with its kept asserts."""
    out = []
    for r in sorted(gen, key=lambda r: (r["round"], int(r["task_id"].split("/")[1]), r["kind"])):
        for kind, k in SUITES:
            if r["kind"] != kind:
                continue
            t = parse.parse_tests(r["reply"], r["done_reason"], entry_points[r["task_id"]])
            if not t.no_verdict:
                out.append({"round": r["round"], "task_id": r["task_id"], "suite": k, "asserts": t.asserts})
    return out


def _one(problem: dict[str, Any], line: str, scorer: Scorer) -> dict[str, Any]:
    suite = {"prompt": problem["prompt"], "test": parse.check_source([line]), "entry_point": problem["entry_point"]}
    res = scorer(canonical_code(problem), suite)
    return {"status": res.status, "detail": res.detail[:300]}


def run_per_assert(gen: list[dict[str, Any]], problems: dict[str, dict[str, Any]], dest: Path,
                   workers: int = 6, scorer: Scorer = score_code, source: str = "") -> list[dict[str, Any]]:
    """Scores each assert alone against the canonical solution. Resumable: records already in
    DEST/raw are kept. SANDBOX_ERROR is infrastructure and is retried (up to 3 times), never stored."""
    eps = {t: p["entry_point"] for t, p in problems.items()}
    jobs = [(s, i, a) for s in suites(gen, eps) for i, a in enumerate(s["asserts"])]
    raw = dest / "raw"

    def path(s: dict[str, Any], i: int) -> Path:
        return raw / f"r{s['round']}" / store.slug(s["task_id"]) / f"{s['suite']}-{i:02d}.json"

    def work(job: tuple[dict[str, Any], int, str]) -> None:
        s, i, line = job
        if store.read(path(s, i)) is not None:
            return
        for _ in range(3):
            res = _one(problems[s["task_id"]], line, scorer)
            if res["status"] != "SANDBOX_ERROR":
                store.write_atomic(path(s, i), {"round": s["round"], "task_id": s["task_id"],
                                                "suite": s["suite"], "index": i, "assert": line, **res})
                return
        raise RuntimeError(f"sandbox error for {s['task_id']} {s['suite']}[{i}]: {res['detail']}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, jobs))
    recs = [r for r in (store.read(path(s, i)) for s, i, _ in jobs) if r is not None]
    assert len(recs) == len(jobs)
    with gzip.open(dest / "asserts.jsonl.gz", "wt", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r, sort_keys=True) + "\n")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False,
                            cwd=Path(__file__).resolve().parent).stdout.strip()
    store.write_atomic(dest / "manifest.json", {"source": source, "code_commit": commit, "records": len(recs),
                                                "limits": "humaneval_official.SandboxLimits() defaults",
                                                "what": "each kept assert alone vs the canonical solution"})
    return recs


def load(dest: Path) -> list[dict[str, Any]]:
    with gzip.open(dest / "asserts.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def summarize(units: list[dict[str, Any]], per_assert: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts only. An assert is *wrong* if it alone does not PASS on the canonical solution."""
    by: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
    for r in per_assert:
        by.setdefault((r["round"], r["task_id"], r["suite"]), []).append(r)
    unit_of = {(u["round"], u["task_id"]): u for u in units}
    out: dict[str, Any] = {}
    for _, k in SUITES:
        keys = sorted(key for key in by if key[2] == k)
        wrong_per_suite = Counter[str]()
        status = Counter[str]()
        single_wrong_valid = 0
        mismatch: list[str] = []
        unscored = 0
        for key in keys:
            rs = by[key]
            status.update(r["status"] for r in rs)
            n_wrong = sum(r["status"] != "PASS" for r in rs)
            wrong_per_suite["3+" if n_wrong >= 3 else str(n_wrong)] += 1
            single_wrong_valid += n_wrong == 1 and len(rs) > 1
            suite_canon = unit_of[key[:2]][f"{k}_canon"]
            if suite_canon is None:
                unscored += 1
            elif (n_wrong == 0) != (suite_canon == "PASS"):
                mismatch.append(f"{key[1]} (suite {suite_canon}, wrong asserts {n_wrong})")
        valid = {key[:2] for key in keys if all(r["status"] == "PASS" for r in by[key])}
        on_valid: dict[str, Counter[str]] = {g: Counter() for g in ("plus", "base")}
        for u in units:
            if (u["round"], u["task_id"]) in valid:
                for g, counter in on_valid.items():
                    t = metrics.truth(u, g)
                    if t is not None:
                        counter[f"{t}|{u[k]}"] += 1
        total = sum(len(by[key]) for key in keys)
        out[k] = {
            "suites": len(keys),
            "asserts_total": total,
            "asserts_wrong": sum(n for s, n in status.items() if s != "PASS"),
            "assert_status": dict(sorted(status.items())),
            "wrong_asserts_per_suite": {b: wrong_per_suite.get(b, 0) for b in ("0", "1", "2", "3+")},
            "valid_without_their_single_wrong_assert": single_wrong_valid,
            "suite_vs_per_assert_mismatches": mismatch,
            "suites_without_suite_level_score": unscored,
            "verdicts_from_suites_valid_on_canonical": {g: dict(sorted(c.items())) for g, c in on_valid.items()},
        }
    return out


def audit_sample(units: list[dict[str, Any]], n_per_suite: int = 15, seed: int = AUDIT_SEED) -> list[tuple[str, str]]:
    """Suites that reject the canonical solution (suite-level `*_canon` not PASS), sampled per A and B
    with a fixed seed. Returns (task_id, suite) pairs, A first."""
    rng = random.Random(seed)
    out: list[tuple[str, str]] = []
    for _, k in SUITES:
        pool = sorted((u["task_id"] for u in units if u[f"{k}_canon"] not in (None, "PASS")),
                      key=lambda t: int(t.split("/")[1]))
        out += [(t, k) for t in sorted(rng.sample(pool, n_per_suite), key=lambda t: int(t.split("/")[1]))]
    return out


def probe_source(line: str, entry_point: str) -> str:
    """A trusted check() that evaluates each side of the assert's comparison, plus every call to the
    entry point, and raises their reprs. Only for asserts that passed the frozen whitelist."""
    if parse.assert_problem(line, entry_point) is not None:
        raise ValueError("not a whitelisted assert")
    test = ast.parse(line).body[0]
    assert isinstance(test, ast.Assert)
    exprs: list[str] = []
    if isinstance(test.test, ast.Compare):
        exprs += [ast.unparse(e) for e in (test.test.left, *test.test.comparators)]
    exprs += [ast.unparse(n) for n in ast.walk(test.test)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == entry_point]
    exprs = list(dict.fromkeys(exprs))
    body = "".join(f"    try:\n        v.append(repr({e}))\n    except Exception as x:\n"
                   f"        v.append('raises ' + str(x))\n" for e in exprs)
    return ("def check(candidate):\n    v = []\n" + body
            + f"    raise RuntimeError('AUDIT ' + repr(list(zip({exprs!r}, v))))\n")


def probe(problem: dict[str, Any], line: str, scorer: Scorer = score_code) -> str:
    suite = {"prompt": problem["prompt"], "test": probe_source(line, problem["entry_point"]),
             "entry_point": problem["entry_point"]}
    res = scorer(canonical_code(problem), suite)
    return str(res.detail)


def recheck_with_plus_canonical(per_assert: list[dict[str, Any]], plus: dict[str, dict[str, Any]], dest: Path,
                                workers: int = 6, scorer: Scorer = score_code, only_failing: bool = True,
                                name: str = "asserts_plus_canonical.jsonl.gz") -> list[dict[str, Any]]:
    """Re-runs every assert that failed on the original HumanEval canonical against the HumanEval+
    canonical (EvalPlus corrected some reference solutions). Same sandbox, same default limits.
    Writes DEST/asserts_plus_canonical.jsonl.gz. Problems missing from HumanEval+ are skipped."""
    failing = [r for r in per_assert if (not only_failing or r["status"] != "PASS") and r["task_id"] in plus]
    raw = dest / "raw_plus"

    def work(r: dict[str, Any]) -> dict[str, Any]:
        p = raw / f"r{r['round']}" / store.slug(r["task_id"]) / f"{r['suite']}-{r['index']:02d}.json"
        old = store.read(p)
        if old is not None:
            return old
        for _ in range(3):
            res = _one(plus[r["task_id"]], r["assert"], scorer)
            if res["status"] != "SANDBOX_ERROR":
                rec = {k: r[k] for k in ("round", "task_id", "suite", "index", "assert")} | {
                    "base_status": r["status"], "plus_canonical_status": res["status"], "detail": res["detail"]}
                store.write_atomic(p, rec)
                return rec
        raise RuntimeError(f"sandbox error for {r['task_id']}: {res['detail']}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        recs = list(ex.map(work, failing))
    with gzip.open(dest / name, "wt", encoding="utf-8") as fh:
        for rec in recs:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return recs


def run_per_assert_vs_solution(gen: list[dict[str, Any]], problems: dict[str, dict[str, Any]], dest: Path,
                               workers: int = 6, scorer: Scorer = score_code) -> list[dict[str, Any]]:
    """Exploratory: each kept assert alone against the MODEL'S OWN solution of that problem and round
    (same sandbox, same default limits as the suite-level `*_sol` jobs). Resumable via DEST/raw_solution.
    Writes DEST/asserts_solution.jsonl.gz. Units whose solution is a MODEL_FAILURE are skipped."""
    eps = {t: p["entry_point"] for t, p in problems.items()}
    sols = {(r["round"], r["task_id"]): parse.parse_solution(r["reply"], r["done_reason"])
            for r in gen if r["kind"] == "solution"}
    jobs = [(s, i, a) for s in suites(gen, eps) for i, a in enumerate(s["asserts"])
            if sols[(s["round"], s["task_id"])].model_failure is None]
    raw = dest / "raw_solution"

    def work(job: tuple[dict[str, Any], int, str]) -> dict[str, Any]:
        s, i, line = job
        p = raw / f"r{s['round']}" / store.slug(s["task_id"]) / f"{s['suite']}-{i:02d}.json"
        old = store.read(p)
        if old is not None:
            return old
        prob = problems[s["task_id"]]
        cand = parse.candidate_module(prob["prompt"], sols[(s["round"], s["task_id"])].code)
        suite = {"prompt": prob["prompt"], "test": parse.check_source([line]), "entry_point": prob["entry_point"]}
        for _ in range(3):
            res = scorer(cand, suite)
            if res.status != "SANDBOX_ERROR":
                rec = {"round": s["round"], "task_id": s["task_id"], "suite": s["suite"], "index": i,
                       "assert": line, "status": res.status, "detail": res.detail[:300]}
                store.write_atomic(p, rec)
                return rec
        raise RuntimeError(f"sandbox error for {s['task_id']} {s['suite']}[{i}]: {res.detail}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        recs = list(ex.map(work, jobs))
    with gzip.open(dest / "asserts_solution.jsonl.gz", "wt", encoding="utf-8") as fh:
        for rec in recs:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return recs


def load_named(dest: Path, name: str) -> list[dict[str, Any]]:
    with gzip.open(dest / name, "rt", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]
