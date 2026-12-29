"""Amendment 5, exploratory: correct code rejected by own tests, model X vs model Y, paired by problem.

  python evaluation/self_test/paired_models.py RUN_X RUN_Y [--round-y N]

For tests A and B separately, at the 100% mark. A problem is included when both models have at least one
officially correct solution with an ACCEPT or REJECT verdict from that test. Per model, p = share of
those solutions rejected (all rounds averaged unless --round-y limits model Y to one round). d = p(Y) -
p(X). Reports the mean of d, the number of problems and a 95% problem-bootstrap interval (10,000
resamples, seed 20261227). Exploratory: defined after the unpaired rates were known.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.self_test import metrics


def per_problem_reject_share(units: list[dict[str, Any]], k: str, ground: str,
                             rnd: int | None = None) -> dict[str, float]:
    acc: dict[str, list[int]] = {}
    for u in units:
        if rnd is not None and u["round"] != rnd:
            continue
        if metrics.truth(u, ground) != "correct" or u[k] not in ("ACCEPT", "REJECT"):
            continue
        c = acc.setdefault(u["task_id"], [0, 0])
        c[0] += u[k] == "REJECT"
        c[1] += 1
    return {t: r / n for t, (r, n) in acc.items()}


def paired_difference(px: dict[str, float], py: dict[str, float],
                      n_boot: int = metrics.BOOT_N, seed: int = metrics.BOOT_SEED) -> dict[str, Any]:
    probs = sorted(set(px) & set(py), key=lambda t: int(t.split("/")[1]))
    d = [py[t] - px[t] for t in probs]
    out: dict[str, Any] = {"problems": len(probs), "mean_x": None, "mean_y": None,
                           "difference_y_minus_x": None, "ci95": None}
    if not d:
        return out
    out["mean_x"] = round(sum(px[t] for t in probs) / len(probs), 4)
    out["mean_y"] = round(sum(py[t] for t in probs) / len(probs), 4)
    out["difference_y_minus_x"] = round(sum(d) / len(d), 4)
    rng = random.Random(seed)
    bs = sorted(sum(d[rng.randrange(len(d))] for _ in d) / len(d) for _ in range(n_boot))
    out["ci95"] = [round(bs[int(0.025 * (n_boot - 1))], 4), round(bs[int(0.975 * (n_boot - 1))], 4)]
    return out


def _units(run: Path) -> list[dict[str, Any]]:
    from evaluation.self_test import report
    man, gen, score = report.load(run)
    return metrics.units_from_records(gen, score, report.entry_points(man))


def main(argv: list[str]) -> int:
    rnd_y = None
    if "--round-y" in argv:
        i = argv.index("--round-y")
        rnd_y = int(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    ux, uy = _units(Path(argv[0])), _units(Path(argv[1]))
    res = {g: {k: paired_difference(per_problem_reject_share(ux, k, g), per_problem_reject_share(uy, k, g, rnd_y))
               for k in ("A", "B")} for g in ("plus", "base")}
    print(json.dumps({"x": argv[0], "y": argv[1], "y_round": rnd_y, "result": res}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
