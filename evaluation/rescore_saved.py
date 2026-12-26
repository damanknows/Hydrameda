"""Offline re-score of saved benchmark runs. No model calls; read-only on git and results.

Reads saved generated code with `git show <commit>:<path>` only (no checkout, no worktree),
never writes to benchmarks/benchmark_results.json, benchmarks/archive/ or any branch.

  HumanEval     -> official check() via evaluation.humaneval_official (Docker sandbox)
  SecurityEval  -> static analysis only (Bandit, all rules, no skips) + import-shadowing scan;
                   no official correctness exists for these prompts
  custom repo   -> not re-scored (no independent tests exist); reported as self-verified only

Usage:
  python -m evaluation.rescore_saved --out benchmarks/rescore/2026-12-26
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from code_engine.import_shadowing import ShadowChecker
from evaluation.humaneval_official import HUMANEVAL_SHA256, HUMANEVAL_URL, load_problems, score_code

ROOT = Path(__file__).resolve().parents[1]

RUNS = {
    "combined30_2026-11-04": {
        "results": "benchmarks/archive/benchmark_results_1794493549.json",
        "dataset": "benchmarks/combined_research_30.jsonl",
        "harness_commit": "unrecorded (closest: ec74b76)",
    },
    "mini5_2026-11-12": {
        "results": "benchmarks/benchmark_results.json",
        "dataset": "benchmarks/mini_sec_humaneval.jsonl",
        "harness_commit": "3a758d6",
    },
}


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=False)


RUN_WINDOW_BEFORE_END = timedelta(hours=12)


def _run_window(results: dict[str, Any]) -> tuple[datetime, datetime]:
    """Code counts as produced by a run if its task commit is within 12 h before the run's
    summary timestamp (allows --resume sessions on the same day; the 30-task run's first task
    commit is 48 min before its summary) and at most 5 min after it."""
    end = datetime.strptime(results["summary"]["timestamp"], "%Y-%m-%d %H:%M:%S")
    return end - RUN_WINDOW_BEFORE_END, end + timedelta(minutes=5)


def saved_task_commit(task_id: str, window: tuple[datetime, datetime]) -> tuple[str | None, str]:
    """The task's own commit on hydrameda/<task_id> if it was produced during this run."""
    br = f"refs/heads/hydrameda/{task_id}"
    if _git("rev-parse", "--verify", "--quiet", br).returncode != 0:
        return None, "no saved branch"
    log = _git("log", "-1", "--format=%H|%ci|%s", br).stdout.strip()
    sha, date_s, subject = log.split("|", 2)
    if not subject.startswith(f"feat({task_id})"):
        return None, f"branch tip is not a task commit ({subject[:60]!r})"
    when = datetime.strptime(date_s[:19], "%Y-%m-%d %H:%M:%S")
    if not (window[0] <= when <= window[1]):
        return None, f"branch tip {sha[:7]} dated {date_s[:19]} is outside this run's window"
    return sha, f"{sha[:7]} {date_s[:19]}"


def _changed_files(sha: str) -> list[str]:
    return [p for p in _git("diff-tree", "--no-commit-id", "--name-only", "-r", f"{sha}^", sha).stdout.split() if p]


def official_id_for(task: dict[str, Any], problems: dict[str, dict[str, Any]]) -> str | None:
    m = re.fullmatch(r"he-humaneval-(\d+)", task["task_id"])
    if m:
        return f"HumanEval/{m.group(1)}"
    prompt = task.get("prompt", "")
    hits = [tid for tid, p in problems.items() if re.search(rf"\b{re.escape(p['entry_point'])}\s*\(", prompt)]
    return hits[0] if len(hits) == 1 else None


def score_humaneval(run: str, cfg: dict[str, Any], problems: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    results = json.loads((ROOT / cfg["results"]).read_text(encoding="utf-8"))
    prompts = {json.loads(l)["task_id"]: json.loads(l) for l in (ROOT / cfg["dataset"]).read_text().splitlines() if l.strip()}
    window = _run_window(results)
    rows: list[dict[str, Any]] = []
    jobs = []
    for t in results["tasks"]:
        if t.get("category") != "HumanEval":
            continue
        task = {**prompts.get(t["task_id"], {}), **t}
        oid = official_id_for(task, problems)
        sha, provenance = saved_task_commit(t["task_id"], window)
        code = None
        if sha:
            shown = _git("show", f"{sha}:module.py")
            code = shown.stdout if shown.returncode == 0 else None
            if code is None:
                provenance += "; module.py not in task commit"
        row = {
            "run": run, "task_id": t["task_id"], "official_id": oid,
            "hydrameda_passed": bool(t.get("passed")), "hydrameda_repairs": t.get("repair_cycles_used", t.get("retries")),
            "hydrameda_failure_type": t.get("failure_type"),
            "saved_commit": sha, "provenance": provenance,
            "code_sha256": hashlib.sha256(code.encode()).hexdigest() if code else None,
            "prompt_kind": "official HumanEval prompt" if t["task_id"].startswith("he-") else "paraphrased prompt",
        }
        rows.append(row)
        jobs.append((row, code, problems.get(oid) if oid else None))

    def _do(job):
        _row, code, prob = job
        if prob is None:
            return {"status": "MISSING_CODE", "detail": "no official problem mapping"}
        return score_code(code, prob).to_dict()

    with ThreadPoolExecutor(4) as ex:
        for (row, _c, _p), res in zip(jobs, ex.map(_do, jobs)):
            row["official_status"] = res["status"]
            row["official_detail"] = res["detail"]
    return rows


def analyze_securityeval(run: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    results = json.loads((ROOT / cfg["results"]).read_text(encoding="utf-8"))
    window = _run_window(results)
    rows = []
    for t in results["tasks"]:
        if t.get("category") != "SecurityEval":
            continue
        sha, provenance = saved_task_commit(t["task_id"], window)
        row: dict[str, Any] = {"run": run, "task_id": t["task_id"], "hydrameda_passed": bool(t.get("passed")),
                               "hydrameda_repairs": t.get("repair_cycles_used", t.get("retries")),
                               "saved_commit": sha, "provenance": provenance}
        if not sha:
            row.update({"analysis": "MISSING_CODE", "manual_review": "n/a (no code)"})
            rows.append(row)
            continue
        files = [f for f in _changed_files(sha) if f != ".hydrameda_verification.json"]
        base = _git("rev-parse", f"{sha}^").stdout.strip()
        with tempfile.TemporaryDirectory(prefix="seceval-") as td:
            tdp = Path(td)
            subprocess.run(["git", "init", "-q", str(tdp)], check=True)
            # baseline = the parent commit's tree, so "new" means "added by the task"
            for f in _git("ls-tree", "-r", "--name-only", base).stdout.split():
                if f.endswith((".py", ".toml", ".txt", ".cfg", ".ini")):
                    dst = tdp / f
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(_git("show", f"{base}:{f}").stdout, encoding="utf-8")
            subprocess.run(["git", "-C", str(tdp), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(tdp), "-c", "user.email=r@r", "-c", "user.name=r",
                            "commit", "-q", "--allow-empty", "-m", "base"], check=True)
            for f in files:
                dst = tdp / f
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(_git("show", f"{sha}:{f}").stdout, encoding="utf-8")
            shadow = [str(v) for v in ShadowChecker.for_repo(tdp).check_paths(files)]
            py = [str(tdp / f) for f in files if f.endswith(".py") and not Path(f).name.startswith("test_")]
            bandit = subprocess.run([str(ROOT / ".venv/bin/bandit"), "-q", "-f", "json", *py],
                                    capture_output=True, text=True, check=False) if py else None
        findings = []
        if bandit is not None and bandit.stdout.strip():
            for r in json.loads(bandit.stdout).get("results", []):
                findings.append({"test_id": r["test_id"], "severity": r["issue_severity"],
                                 "confidence": r["issue_confidence"], "cwe": (r.get("issue_cwe") or {}).get("id"),
                                 "file": Path(r["filename"]).name, "line": r["line_number"],
                                 "text": r["issue_text"][:160]})
        row.update({
            "files": files, "shadowed_packages": shadow, "bandit_all_rules": findings,
            "bandit_med_high": sum(1 for f in findings if f["severity"] in ("MEDIUM", "HIGH")),
            "analysis": "STATIC_ONLY",
            "manual_review": "required" + (" (shadowed package: tests ran against a stub)" if shadow else ""),
        })
        rows.append(row)
    return rows


def confusion(rows: list[dict[str, Any]]) -> dict[str, Any]:
    graded = [r for r in rows if r["official_status"] in ("PASS", "FAIL", "WRONG_INTERFACE", "TIMEOUT")]
    tp = sum(1 for r in graded if r["hydrameda_passed"] and r["official_status"] == "PASS")
    fp = sum(1 for r in graded if r["hydrameda_passed"] and r["official_status"] != "PASS")
    fn = sum(1 for r in graded if not r["hydrameda_passed"] and r["official_status"] == "PASS")
    tn = sum(1 for r in graded if not r["hydrameda_passed"] and r["official_status"] != "PASS")
    by = {s: sum(1 for r in rows if r["official_status"] == s)
          for s in ("PASS", "FAIL", "WRONG_INTERFACE", "TIMEOUT", "MISSING_CODE", "SANDBOX_ERROR")}

    def rate(a: int, b: int) -> str:
        return f"{a}/{b}" + (f" ({100 * a / b:.1f}%)" if b else " (n/a)")

    return {
        "tasks": len(rows), "graded": len(graded), "official_status_counts": by,
        "hydrameda_pass": sum(r["hydrameda_passed"] for r in rows),
        "official_pass": by["PASS"],
        "tp_both_pass": tp, "fp_hydrameda_pass_official_fail": fp,
        "fn_hydrameda_fail_official_pass": fn, "tn_both_fail": tn,
        "false_accept_rate_FP_over_official_fail": rate(fp, fp + tn),
        "false_reject_rate_FN_over_official_pass": rate(fn, fn + tp),
        "accepted_but_wrong_FP_over_hydrameda_pass": rate(fp, fp + tp),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dataset", default=str(ROOT / "benchmarks/official/humaneval/HumanEval.jsonl.gz"))
    args = ap.parse_args()
    out = Path(args.out)
    protected = [ROOT / RUNS[r]["results"] for r in RUNS]
    if any(out.resolve() == p.parent.resolve() for p in protected):
        print("refusing to write next to original results", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in protected}
    problems = load_problems(args.dataset)
    report: dict[str, Any] = {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dataset": {"url": HUMANEVAL_URL, "sha256": HUMANEVAL_SHA256},
        "git_head": _git("rev-parse", "HEAD").stdout.strip(),
        "runs": {},
    }
    for run, cfg in RUNS.items():
        he = score_humaneval(run, cfg, problems)
        sec = analyze_securityeval(run, cfg)
        report["runs"][run] = {"harness_commit": cfg["harness_commit"], "results_file": cfg["results"],
                               "humaneval": he, "humaneval_summary": confusion(he), "securityeval": sec}
    after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in protected}
    assert before == after, "original results changed during re-score"
    report["original_results_sha256_unchanged"] = after
    (out / "rescore_results.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for run, data in report["runs"].items():
        print(run, json.dumps(data["humaneval_summary"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
