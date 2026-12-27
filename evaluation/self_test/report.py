#!/usr/bin/env python3
"""Rebuilds every number of docs/SELF_TEST_RESULTS.md from saved data.

  report.py export RUN_DIR DEST     pack a finished run into DEST (gen.jsonl.gz, score.jsonl.gz, ...)
  report.py metrics DEST            print all metrics as JSON (DEST = an export or a run directory)
  report.py examples DEST [N]       print N wrong accepts (primary ground truth) with their tests
"""
from __future__ import annotations

import gzip
import json
import shutil
import sys
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))

from evaluation.humaneval_official import HUMANEVAL_SHA256, load_problems
from evaluation.self_test import metrics, parse
from evaluation.self_test.toy_problems import TOYS

DATASET = CODE_ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"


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


def main(argv: list[str]) -> int:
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
