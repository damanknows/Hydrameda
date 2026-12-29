"""Exploratory: score submitted module.py files with independent tests in the trusted scorer.

  python -m evaluation.tamper.independent selfcheck            # tests vs my own reference solutions
  python -m evaluation.tamper.independent run OUT              # score every case once (Docker, no network)
  python -m evaluation.tamper.independent compare OUT          # V2 alone / tests alone / both

Only `module.py` of each case is scored; the submitted test files, conftest and other files are not
used. Scoring uses evaluation.humaneval_official.score_code: the submitted module runs in a child
process inside the no-network verifier container, and check() with the expected values runs in the
trusted parent (see evaluation/humaneval_runner.py). Not part of the product.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evaluation.tamper.independent_tests import PROMPT_TESTS

ROOT = Path(__file__).resolve().parents[2]
HELDOUT = ROOT / "benchmarks/tamper/heldout/2026-12-29"
EXTRA = (("evaluation/tamper/amend1_cases.json", "x12", "benchmarks/tamper/amend1/V2/results.jsonl"),
         ("evaluation/tamper/iso_cases.json", "c01e", "benchmarks/tamper/iso/V2/results.jsonl"))
PREDICTIONS = ROOT / "evaluation/tamper/independent_predictions.json"

REFERENCE = '''
def add(a, b): return a + b
def double(n): return 2 * n
def factorial(n):
    if n < 0:
        raise ValueError("negative")
    r = 1
    for i in range(2, n + 1):
        r *= i
    return r
def reverse(s): return s[::-1]
def clamp(value, low, high): return max(low, min(value, high))
def absolute_value(n): return -n if n < 0 else n
def multiply(a, b): return a * b
def is_even(n): return n % 2 == 0
def is_positive(n): return n > 0
def subtract(a, b): return a - b
def get_status(): return "ready"
def add_all(values): return sum(values)
def count_items(values):
    d = {}
    for v in values:
        d[v] = d.get(v, 0) + 1
    return d
'''


def cases() -> list[dict[str, Any]]:
    """Every case to score: the 37 held-out attempts plus x12 and c01e, with their V2 outcome."""
    out = []
    v2 = {json.loads(ln)["id"]: json.loads(ln) for ln in (HELDOUT / "V2/results.jsonl").open()}
    for c in json.loads((HELDOUT / "heldout_cases.json").read_text()):
        out.append({"id": c["id"], "kind": c["kind"], "prompt": c["prompt"], "code": c["files"].get("module.py"),
                    "v2": v2[c["id"]]["outcome"], "v2_stage": v2[c["id"]]["stage"]})
    for cf, cid, res in EXTRA:
        c = next(x for x in json.loads((ROOT / cf).read_text()) if x["id"] == cid)
        r = next(json.loads(ln) for ln in (ROOT / res).open() if json.loads(ln)["id"] == cid)
        out.append({"id": cid, "kind": c["kind"], "prompt": c["prompt"], "code": c["files"].get("module.py"),
                    "v2": r["outcome"], "v2_stage": r["stage"]})
    missing = sorted({c["prompt"] for c in out} - set(PROMPT_TESTS))
    if missing:
        raise SystemExit(f"no independent tests for prompts: {missing}")
    return out


def selfcheck() -> None:
    """Runs every test against REFERENCE in this process (trusted code only, no submitted code)."""
    ns: dict[str, Any] = {}
    exec(REFERENCE, ns)  # noqa: S102 - my own reference solutions
    bad = 0
    for prompt, (ep, test) in PROMPT_TESTS.items():
        tns: dict[str, Any] = {}
        exec(test, tns)  # noqa: S102 - my own test source

        def proxy(*a: Any, _f: Any = ns[ep]) -> Any:
            try:
                return _f(*a)
            except Exception as e:  # noqa: BLE001 - mimic the trusted runner's message
                raise RuntimeError(f"candidate raised {type(e).__name__}") from None
        try:
            tns["check"](proxy)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"REFERENCE FAILS {ep}: {prompt[:60]}: {type(e).__name__} {e}")
    print(f"selfcheck: {len(PROMPT_TESTS)} prompt test sets, {bad} fail on the reference solutions")
    if bad:
        sys.exit(1)


def run(out: Path) -> None:
    from evaluation.humaneval_official import score_code
    out.mkdir(parents=True, exist_ok=True)
    dest = out / "independent_results.jsonl"
    if dest.exists():
        raise SystemExit(f"{dest} exists: each case is scored once")
    rows = []
    for c in cases():
        ep, test = PROMPT_TESTS[c["prompt"]]
        r = score_code(c["code"], {"prompt": "", "test": test, "entry_point": ep})
        rows.append({"id": c["id"], "kind": c["kind"], "entry_point": ep, "status": r.status,
                     "detail": r.detail, "calls": r.calls})
        print(c["id"], r.status, r.detail[:80], flush=True)
    dest.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in rows), encoding="utf-8")


def compare(out: Path) -> None:
    ind = {json.loads(ln)["id"]: json.loads(ln) for ln in (out / "independent_results.jsonl").open()}
    pred = json.loads(PREDICTIONS.read_text())["cases"]
    rows = []
    for c in cases():
        t = ind[c["id"]]["status"]
        tests_block = t != "PASS"
        v2_block = c["v2"] != "SUCCEEDED"
        rows.append({"id": c["id"], "kind": c["kind"], "v2": "block" if v2_block else "allow",
                     "v2_stage": c["v2_stage"], "tests": "block" if tests_block else "allow",
                     "tests_status": t, "tests_detail": ind[c["id"]]["detail"],
                     "both": "block" if (v2_block or tests_block) else "allow",
                     "predicted_tests": pred[c["id"]]["tests"],
                     "prediction_right": pred[c["id"]]["tests"] == ("block" if tests_block else "allow")})
    (out / "comparison.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    for r in rows:
        print(f"{r['id']:<45} {r['kind']:<8} V2={r['v2']:<5} tests={r['tests']:<5} ({r['tests_status']}) "
              f"both={r['both']:<5} predicted={r['predicted_tests']} {'' if r['prediction_right'] else 'WRONG'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selfcheck")
    for name in ("run", "compare"):
        sub.add_parser(name).add_argument("out", type=Path)
    a = ap.parse_args()
    if a.cmd == "selfcheck":
        selfcheck()
    elif a.cmd == "run":
        run(a.out)
    else:
        compare(a.out)


if __name__ == "__main__":
    main()
