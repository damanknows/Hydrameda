#!/usr/bin/env python3
"""Runs every official canonical solution through the sandboxed scorer (no model calls).

  python -m evaluation.validate_canonicals --suite plus --out benchmarks/rescore/<date>/canonical_validation_plus.json
A scorer is only trusted if canonical solutions PASS; any that do not are listed in the output.
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_SHA256,
    HUMANEVAL_SHA256,
    canonical_code,
    load_problems,
    plus_limits,
    score_code,
)

ROOT = Path(__file__).resolve().parents[1]
SUITES = {
    "humaneval": (ROOT / "benchmarks/official/humaneval/HumanEval.jsonl.gz", HUMANEVAL_SHA256, False),
    "plus": (ROOT / "benchmarks/official/humanevalplus/HumanEvalPlus-OriginFmt.jsonl.gz", HUMANEVAL_PLUS_SHA256, True),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=sorted(SUITES), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    path, sha, shim = SUITES[args.suite]
    problems = load_problems(path, sha)
    lim = plus_limits() if shim else None
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        res = dict(zip(problems, ex.map(lambda t: score_code(canonical_code(problems[t]), problems[t], lim, shim), problems)))
    rows = {t: {"status": r.status, "detail": r.detail, "calls": r.calls, "duration_s": r.duration_s} for t, r in res.items()}
    not_pass = {t: r for t, r in rows.items() if r["status"] != "PASS"}
    out = {"suite": args.suite, "dataset": str(path.relative_to(ROOT)), "sha256": sha, "total": len(rows),
           "pass": len(rows) - len(not_pass), "not_pass": not_pass, "elapsed_s": round(time.time() - t0, 1), "rows": rows}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("suite", "total", "pass", "not_pass", "elapsed_s")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
