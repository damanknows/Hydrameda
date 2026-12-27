#!/usr/bin/env python3
"""Human labelling of the 30 audited suites, and agreement between two labellers.

  labelling.py sheet EXPORT_DIR ASSERTS_DIR OUT.csv    build a blank sheet (probes run in the sandbox)
  labelling.py agree SHEET1.csv SHEET2.csv             percent agreement and Cohen's kappa

The sheet has no labels or hints from the AI annotator: only the problem text, the assert, its expected
value (the assert's right-hand side, as written by the model) and the reference solution's output for
the assert's call, computed in the no-network sandbox. Definitions: docs/SELF_TEST_LABELLING_GUIDE.md.
"""
from __future__ import annotations

import ast
import csv
import json
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))

from evaluation.humaneval_official import canonical_code, score_code
from evaluation.self_test import parse

LABELS = ("wrong expected value", "exact float comparison", "invalid input", "misread problem",
          "reference solution wrong", "harness or parser fault", "other")
COLUMNS = ("case_id", "task_id", "suite", "problem", "assert", "expected_value", "reference_output",
           "label", "comment")


def sides(line: str, entry_point: str) -> tuple[str, str]:
    """(call side, expected side) of a whitelisted assert. A bare `assert expr` expects a truthy value."""
    if parse.assert_problem(line, entry_point) is not None:
        raise ValueError("not a whitelisted assert")
    node = ast.parse(line).body[0]
    assert isinstance(node, ast.Assert)
    t = node.test
    if isinstance(t, ast.Compare) and len(t.comparators) == 1:
        op = {ast.Eq: "", ast.NotEq: "!= ", ast.Is: "is ", ast.IsNot: "is not ", ast.Lt: "< ", ast.LtE: "<= ",
              ast.Gt: "> ", ast.GtE: ">= ", ast.In: "in ", ast.NotIn: "not in "}.get(type(t.ops[0]), "? ")
        return ast.unparse(t.left), op + ast.unparse(t.comparators[0])
    return ast.unparse(t), "a true value"


def probe_value(problem: dict[str, Any], expr: str, scorer: Callable[..., Any] = score_code) -> str:
    """repr of one (whitelisted) expression evaluated against the reference solution, in the sandbox."""
    test = ("def check(candidate):\n    try:\n        v = repr(" + expr + ")\n"
            "    except Exception as x:\n        v = 'raises: ' + str(x)\n    raise RuntimeError('VALUE ' + v)\n")
    res = scorer(canonical_code(problem), {"prompt": problem["prompt"], "test": test,
                                           "entry_point": problem["entry_point"]})
    d = str(res.detail)
    return d.split("VALUE ", 1)[1] if "VALUE " in d else f"(no value: {d})"


def build_sheet(cases: list[dict[str, Any]], problems: dict[str, dict[str, Any]],
                scorer: Callable[..., Any] = score_code) -> list[dict[str, str]]:
    rows = []
    for n, c in enumerate(cases, 1):
        p = problems[c["task_id"]]
        call, expected = sides(c["first_wrong"], p["entry_point"])
        rows.append({"case_id": f"C{n:02d}", "task_id": c["task_id"], "suite": c["suite"], "problem": p["prompt"],
                     "assert": c["first_wrong"], "expected_value": expected,
                     "reference_output": probe_value(p, call, scorer), "label": "", "comment": ""})
    return rows


def write_sheet(rows: list[dict[str, str]], out: Path) -> None:
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def read_labels(path: Path) -> dict[str, str]:
    with path.open(newline="", encoding="utf-8") as fh:
        return {r["case_id"]: r["label"].strip().lower() for r in csv.DictReader(fh)}


def agreement(a: dict[str, str], b: dict[str, str]) -> dict[str, Any]:
    """Percent agreement and Cohen's kappa over cases labelled in both sheets with a known label."""
    if set(a) != set(b):
        raise ValueError("the two sheets do not have the same case_ids")
    bad = sorted({v for v in (*a.values(), *b.values()) if v and v not in LABELS})
    if bad:
        raise ValueError(f"unknown labels: {bad}")
    ids = sorted(i for i in a if a[i] and b[i])
    n = len(ids)
    if n == 0:
        return {"cases_compared": 0, "unlabelled_in_either": len(a)}
    po = sum(a[i] == b[i] for i in ids) / n
    ca, cb = Counter(a[i] for i in ids), Counter(b[i] for i in ids)
    pe = sum(ca[x] * cb[x] for x in LABELS) / (n * n)
    kappa = None if pe == 1 else (po - pe) / (1 - pe)
    return {"cases_compared": n, "unlabelled_in_either": len(a) - n, "percent_agreement": round(100 * po, 1),
            "expected_agreement": round(100 * pe, 1), "cohens_kappa": None if kappa is None else round(kappa, 3),
            "disagreements": [{"case_id": i, "sheet1": a[i], "sheet2": b[i]} for i in ids if a[i] != b[i]]}


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "sheet":
        from evaluation.self_test import report

        src, adir, out = Path(argv[1]), Path(argv[2]), Path(argv[3])
        man, _, _ = report.load(src)
        cases = json.loads((adir / "audit.json").read_text(encoding="utf-8"))
        write_sheet(build_sheet(cases, report._problems(man)), out)
        return 0
    if len(argv) == 3 and argv[0] == "agree":
        print(json.dumps(agreement(read_labels(Path(argv[1])), read_labels(Path(argv[2]))), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
