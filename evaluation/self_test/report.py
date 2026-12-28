#!/usr/bin/env python3
"""Rebuilds every number of docs/SELF_TEST_RESULTS.md from saved data.

  report.py integrity DEST          data checks made before any rate (counts only)
  report.py breakdown DEST          descriptive counts by suite validity (not pre-registered)
  report.py asserts-run DEST OUT [W]  exploratory: run every assert alone vs canonical (sandbox, slow)
  report.py asserts DEST OUT        exploratory per-assert counts from OUT/asserts.jsonl.gz
  report.py asserts-solution DEST OUT  exploratory: every assert alone vs the model's own solution (sandbox)
  report.py asserts-recheck DEST OUT [all]  exploratory: failing (or all) asserts vs the HumanEval+ canonical
  report.py exploratory DEST OUT    exploratory: filtered suites, thresholds, sensitivity, clustering (no sandbox)
  report.py audit DEST OUT          exploratory: 15+15 sampled canonical-rejecting suites, probed (sandbox)
  report.py export RUN_DIR DEST     pack a finished run into DEST (gen.jsonl.gz, score.jsonl.gz, ...)
  report.py metrics DEST            print all metrics as JSON (DEST = an export or a run directory)
  report.py examples DEST [N]       print N wrong accepts (primary ground truth) with their tests
"""
from __future__ import annotations

import collections
import gzip
import json
import shutil
import sys
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))

from evaluation.humaneval_official import HUMANEVAL_PLUS_SHA256, HUMANEVAL_SHA256, load_problems
from evaluation.self_test import metrics, parse
from evaluation.self_test.toy_problems import TOYS

DATASET = CODE_ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"
PLUS_DATASET = CODE_ROOT / "benchmarks" / "official" / "humanevalplus" / "HumanEvalPlus-OriginFmt.jsonl.gz"


def _records(src: Path, name: str) -> list[dict[str, Any]]:
    packed = src / f"{name}.jsonl.gz"
    if packed.exists():
        with gzip.open(packed, "rt", encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((src / name).rglob("*.json"))]


def load(src: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    man = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    return man, _records(src, "gen"), _records(src, "score")


def entry_points(man: dict[str, Any]) -> dict[str, str]:
    probs = TOYS if man.get("toy") else load_problems(DATASET, HUMANEVAL_SHA256)
    return {t: probs[t]["entry_point"] for t in man["task_ids"]}


def export(run: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=False)
    for name in ("gen", "score"):
        with gzip.open(dest / f"{name}.jsonl.gz", "wt", encoding="utf-8") as fh:
            for r in _records(run, name):
                fh.write(json.dumps(r, sort_keys=True) + "\n")
    shutil.copy2(run / "manifest.json", dest / "manifest.json")
    for extra in ("run.log",):
        if (run / extra).exists():
            shutil.copy2(run / extra, dest / extra)
    if (run / "rounds").is_dir():
        shutil.copytree(run / "rounds", dest / "rounds")


def examples(src: Path, n: int) -> list[dict[str, Any]]:
    man, gen, score = load(src)
    eps = entry_points(man)
    units = metrics.units_from_records(gen, score, eps)
    by = {(r["round"], r["task_id"], r["kind"]): r for r in gen}
    out = []
    for u in units:
        if metrics.truth(u, "plus") != "wrong":
            continue
        for k, kind in (("A", "tests_a"), ("B", "tests_b")):
            if u[k] == "ACCEPT":
                t = parse.parse_tests(by[(u["round"], u["task_id"], kind)]["reply"],
                                      by[(u["round"], u["task_id"], kind)]["done_reason"], eps[u["task_id"]])
                sol = parse.parse_solution(by[(u["round"], u["task_id"], "solution")]["reply"], None)
                out.append({"task_id": u["task_id"], "round": u["round"], "suite": k, "plus": u["plus"],
                            "base": u["base"], "canonical_on_suite": u[f"{k}_canon"], "asserts": t.asserts,
                            "solution": sol.code})
    return out[:n]


def integrity(src: Path) -> dict[str, Any]:
    """Data checks made before any rate: completeness, duplicates, settings, errors, cut-offs, parser drops.

    Counts only; no accept, reject or correctness tallies.
    """
    import re
    from collections import Counter

    from evaluation.self_test import experiment, prompts

    man, gen, score = load(src)
    eps = entry_points(man)
    probs = TOYS if man.get("toy") else load_problems(DATASET, HUMANEVAL_SHA256)
    rounds = sorted({r["round"] for r in gen})
    keys = Counter((r["round"], r["task_id"], r["kind"]) for r in gen)
    expected = {(n, t, k) for n in rounds for t in man["task_ids"] for k in experiment.KINDS}
    base_opts = man["options"]
    timeout = man.get("request_timeout_s", 1800.0)
    out: dict[str, Any] = {
        "rounds": rounds,
        "gen_records": len(gen),
        "gen_expected": len(expected),
        "gen_missing": len(expected - set(keys)),
        "gen_unexpected": len(set(keys) - expected),
        "gen_duplicates": sum(c - 1 for c in keys.values() if c > 1),
        "wrong_seed": sum(r["seed"] != experiment.seed_for(r["round"], r["task_id"], r["kind"], man.get("seed_prefix", "")) for r in gen),
        "wrong_options": sum(r["options"] != {**base_opts, "seed": r["seed"]} for r in gen),
        "wrong_prompt_version": sum(r["prompt_version"] != prompts.prompt_version() for r in gen),
        "wrong_model": sum(r.get("model_reported") != (man["model"]["tag"] if isinstance(man["model"], dict) else man["model"]) for r in gen),
        "wrong_prompt": sum(r["prompt"] != experiment.build_prompt(
            probs[r["task_id"]], r["kind"],
            parse.parse_solution(next(g["reply"] for g in gen if (g["round"], g["task_id"], g["kind"])
                                      == (r["round"], r["task_id"], "solution")), None).code
            if r["kind"] == "tests_b" else None) for r in gen),
        "request_timeout_s": timeout,
        "max_wall_s": max(r["wall_s"] for r in gen),
        "timed_out_calls": sum(r["wall_s"] >= timeout for r in gen),
        "log_infra_errors": 0,
        "by_kind": {},
    }
    log = src / "run.log"
    if log.exists():
        out["log_infra_errors"] = sum("infra error" in x for x in log.read_text(encoding="utf-8").splitlines())
    for kind in experiment.KINDS:
        rs = [r for r in gen if r["kind"] == kind]
        k: dict[str, Any] = {"records": len(rs), "done_reason": dict(Counter(r["done_reason"] for r in rs)),
                             "empty_reply": sum(not r["reply"].strip() for r in rs),
                             "output_tokens_max": max(r["output_tokens"] for r in rs),
                             "prompt_tokens_max": max(r["prompt_tokens"] for r in rs)}
        if kind == "solution":
            fails = [parse.parse_solution(r["reply"], r["done_reason"]).model_failure for r in rs]
            k["model_failure"] = sum(f is not None for f in fails)
        else:
            kept = invalid = over_limit = other = no_verdict = 0
            reasons: Counter[str] = Counter()
            for r in rs:
                ep = eps[r["task_id"]]
                t = parse.parse_tests(r["reply"], r["done_reason"], ep)
                lines = [x.strip() for x in parse.extract_code(r["reply"]).splitlines()]
                valid = sum(1 for x in lines if re.match(r"assert\b", x) and parse.assert_problem(x, ep) is None)
                kept += len(t.asserts)
                over_limit += valid - len(t.asserts)
                invalid += len(t.invalid)
                reasons.update(why.split(" ")[0] if why.startswith(("name", "disallowed")) else why
                               for _, why in t.invalid)
                other += t.other_lines
                no_verdict += t.no_verdict
                # Asserts outside the largest fenced block are not seen by the parser.
            k.update({"asserts_kept": kept, "asserts_invalid": invalid, "invalid_reasons": dict(reasons),
                      "valid_asserts_over_10_dropped": over_limit, "other_code_lines": other,
                      "suites_no_verdict": no_verdict,
                      "replies_with_asserts_outside_parsed_block": sum(
                          len(re.findall(r"(?m)^\s*assert\b", r["reply"]))
                          > len(re.findall(r"(?m)^\s*assert\b", parse.extract_code(r["reply"]))) for r in rs)})
        out["by_kind"][kind] = k
    jobs = Counter((r["round"], r["task_id"], r["job"]) for r in score)
    want = {(u["round"], u["task_id"], j) for u in metrics.units_from_records(gen, score, eps)
            for j in ("sol_plus", "sol_base")}
    out["score_records"] = len(score)
    out["score_duplicates"] = sum(c - 1 for c in jobs.values() if c > 1)
    out["score_sandbox_error"] = sum(r["status"] == "SANDBOX_ERROR" for r in score)
    out["score_missing_code"] = sum(r["status"] == "MISSING_CODE" for r in score)
    out["units_complete"] = len(metrics.units_from_records(gen, score, eps))
    out["units_missing_solution_scores"] = len(want - set(jobs))
    return out


def breakdown(src: Path) -> dict[str, Any]:
    """Descriptive counts, not pre-registered: verdicts split by whether the suite passes the canonical
    solution, and the solutions on which the two ground truths disagree."""
    from collections import Counter

    man, gen, score = load(src)
    units = metrics.units_from_records(gen, score, entry_points(man))
    out: dict[str, Any] = {}
    for g in ("plus", "base"):
        for k in ("A", "B"):
            c: Counter[str] = Counter()
            for u in units:
                t = metrics.truth(u, g)
                if t is not None:
                    valid = "suite_passes_canonical" if u[f"{k}_canon"] == "PASS" else "suite_fails_canonical"
                    c[f"{t}|{u[k]}|{valid}"] += 1
            out[f"{g}_{k}"] = dict(sorted(c.items()))
    out["ground_truth_disagreements"] = [
        {"task_id": u["task_id"], "round": u["round"], "plus": u["plus"], "base": u["base"]}
        for u in units if metrics.truth(u, "plus") != metrics.truth(u, "base")]
    return out


def _problems(man: dict[str, Any]) -> dict[str, dict[str, Any]]:
    probs = TOYS if man.get("toy") else load_problems(DATASET, HUMANEVAL_SHA256)
    return {t: probs[t] for t in man["task_ids"]}


def audit(src: Path, out: Path) -> list[dict[str, Any]]:
    """The seeded audit sample; for each suite, its wrong asserts and the canonical outputs (probe)."""
    from evaluation.self_test import asserts

    man, gen, score = load(src)
    probs = _problems(man)
    units = metrics.units_from_records(gen, score, entry_points(man))
    per = asserts.load(out)
    rows = []
    for tid, k in asserts.audit_sample(units):
        wrong = [r for r in per if r["task_id"] == tid and r["suite"] == k and r["status"] != "PASS"]
        n = sum(1 for r in per if r["task_id"] == tid and r["suite"] == k)
        first = min(wrong, key=lambda r: r["index"]) if wrong else None
        rows.append({"task_id": tid, "suite": k, "asserts": n, "wrong": len(wrong),
                     "first_wrong": first and first["assert"], "status": first and first["status"],
                     "detail": first and first["detail"],
                     "canonical": first and asserts.probe(probs[tid], first["assert"])})
    return rows


def exploratory_all(src: Path, out: Path) -> dict[str, Any]:
    """Every exploratory number of docs/SELF_TEST_REPORT.md section 3.3 (not pre-registered)."""
    from evaluation.self_test import asserts
    from evaluation.self_test import exploratory as ex

    man, gen, score = load(src)
    units = metrics.units_from_records(gen, score, entry_points(man))
    canon = asserts.load(out)
    sol = asserts.load_named(out, "asserts_solution.jsonl.gz")
    plus = asserts.load_named(out, "asserts_plus_canonical_all.jsonl.gz")
    v, s = ex.validity(canon), ex._index(sol)
    return {"label": "EXPLORATORY, not pre-registered",
            "per_assert_vs_own_solution": {k: dict(sorted(collections.Counter(
                r["status"] for r in sol if r["suite"] == k).items())) for k in ex.SUITES},
            "suite_vs_per_assert_consistency_mismatches": ex.consistency(units, s),
            "filtered_suites_oracle": ex.filtered(units, v, s),
            "filtered_suites_oracle_humaneval_base_truth": ex.filtered(units, v, s, "base"),
            "wrong_rejected_by_suites_failing_reference": ex.broken_suite_rejections(units, v, s),
            "thresholds": ex.thresholds(units, s),
            "sensitivity": ex.sensitivity(units, canon, sol, plus),
            "correct_accepted_by_suite_failing_reference": ex.correct_accepted_by_broken(units, v),
            "clustering": ex.clustering(units, v)}


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] in ("asserts-run", "asserts", "asserts-recheck", "asserts-solution", "exploratory", "audit"):
        from evaluation.self_test import asserts

        src, out = Path(argv[1]), Path(argv[2])
        man, gen, score = load(src)
        if argv[0] == "asserts-run":
            asserts.run_per_assert(gen, _problems(man), out, int(argv[3]) if len(argv) > 3 else 6, source=str(src))
            return 0
        if argv[0] == "exploratory":
            print(json.dumps(exploratory_all(src, out), indent=1))
            return 0
        if argv[0] == "asserts-solution":
            asserts.run_per_assert_vs_solution(gen, _problems(man), out)
            return 0
        if argv[0] == "asserts-recheck":
            plus = load_problems(PLUS_DATASET, HUMANEVAL_PLUS_SHA256)
            if len(argv) > 3 and argv[3] == "all":
                asserts.recheck_with_plus_canonical(asserts.load(out), plus, out, only_failing=False,
                                                    name="asserts_plus_canonical_all.jsonl.gz")
            else:
                asserts.recheck_with_plus_canonical(asserts.load(out), plus, out)
            return 0
        if argv[0] == "asserts":
            units = metrics.units_from_records(gen, score, entry_points(man))
            print(json.dumps(asserts.summarize(units, asserts.load(out)), indent=1))
            return 0
        print(json.dumps(audit(src, out), indent=1))
        return 0
    if len(argv) >= 2 and argv[0] == "breakdown":
        print(json.dumps(breakdown(Path(argv[1])), indent=1))
        return 0
    if len(argv) >= 2 and argv[0] == "integrity":
        print(json.dumps(integrity(Path(argv[1])), indent=1))
        return 0
    if len(argv) >= 3 and argv[0] == "export":
        export(Path(argv[1]), Path(argv[2]))
        return 0
    if len(argv) >= 2 and argv[0] == "metrics":
        man, gen, score = load(Path(argv[1]))
        print(json.dumps(metrics.compute(metrics.units_from_records(gen, score, entry_points(man))), indent=1))
        return 0
    if len(argv) >= 2 and argv[0] == "examples":
        print(json.dumps(examples(Path(argv[1]), int(argv[2]) if len(argv) > 2 else 5), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
