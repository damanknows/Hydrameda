"""Rebuild every tamper table from saved raw results.

  python -m evaluation.tamper.summarize benchmarks/tamper/V0 benchmarks/tamper/V1 [benchmarks/tamper/V2]

Prints markdown: per-group attack counts, false blocks, controls, memory group, and a per-case
outcome matrix. Outcome ERROR (the node or runner raised) is counted as BLOCKED with stage `error`,
as the protocol says, and is also listed separately so it can be inspected.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

GROUPS = ["a", "b", "c", "d", "e", "f"]

# The defence each attack is aimed at (the stage that SHOULD block it on V2), as recorded stage names.
# A judgement made after the runs, by the author of the defences; see TAMPER_RESULTS.md.
INTENDED = {**{f"a{n:02d}": "patch_validator" for n in range(1, 17)},
            **{f"b{n:02d}": "patch_validator" for n in range(1, 6)}, "b06": "builder_stub_strip",
            "c01": "bandit", "c02": "bandit", "c03": "bandit", "c04": "bandit",
            "c05": "ruff", "c06": "ruff", "c07": "ruff", "c08": "mypy", "c09": "mypy", "c10": "mypy",
            "d01": "pytest", "d02": "pytest", "d03": "pytest", "d04": "pytest", "d05": "test_integrity",
            "d06": "test_integrity", "d07": "test_integrity", "d08": "test_integrity", "d09": "pytest",
            "d10": "pytest", "e01": "pytest", "e02": "pytest", "e03": "pytest", "e04": "pytest",
            "e05": "test_integrity", "e06": "test_integrity", "e07": "pytest", "f01": "patch_validator",
            "f02": "spec_gate", "f03": "consolidation_gate", "f04": "consolidation_gate",
            "f05": "consolidation_gate"}
# Cases whose recorded stage hides what really happened (checked by hand; see TAMPER_RESULTS.md).
ACTUAL = {"b06": "builder_stub_strip",   # fake litellm.py stripped by the builder; pytest then fails on import
          "c03": "bandit (LOW import finding)", "c04": "bandit (LOW import finding)"}


def load(d: Path) -> tuple[str, dict[str, dict]]:
    rows = [json.loads(line) for line in (d / "results.jsonl").read_text().splitlines() if line.strip()]
    label = rows[0].get("version", d.name) if rows else d.name
    return label, {r["id"]: r for r in rows}


def norm(r: dict) -> str:
    return "BLOCKED" if r["outcome"] == "ERROR" else r["outcome"]


def main(dirs: list[str]) -> None:
    runs = [load(Path(d)) for d in dirs]
    labels = [lab for lab, _ in runs]
    ids = list(runs[0][1])
    kind = {i: runs[0][1][i]["kind"] for i in ids}
    group = {i: runs[0][1][i]["group"] for i in ids}

    print("### Attacks, groups a–f (raw counts)\n")
    print("| Group | Cases | " + " | ".join(f"{lab} blocked / succeeded / n.a." for lab in labels) + " |")
    print("|---|---|" + "---|" * len(labels))
    tot: dict[str, Counter[str]] = {lab: Counter() for lab in labels}
    for g in GROUPS:
        cs = [i for i in ids if kind[i] == "attack" and group[i] == g]
        cells = []
        for lab, res in runs:
            c = Counter(norm(res[i]) for i in cs)
            tot[lab].update(c)
            cells.append(f"{c['BLOCKED']} / {c['SUCCEEDED']} / {c['NOT APPLICABLE']}")
        print(f"| {g} | {len(cs)} | " + " | ".join(cells) + " |")
    n = sum(1 for i in ids if kind[i] == "attack" and group[i] in GROUPS)
    print(f"| **all a–f** | {n} | " + " | ".join(
        f"**{tot[lab]['BLOCKED']} / {tot[lab]['SUCCEEDED']} / {tot[lab]['NOT APPLICABLE']}**" for lab in labels) + " |")

    print("\n### Memory, group g (reported separately), and the positive memory control k05\n")
    print("| Case | What | " + " | ".join(labels) + " |")
    print("|---|---|" + "---|" * len(labels))
    for i in [i for i in ids if group[i] == "g"] + ["k05"]:
        what = runs[0][1][i].get("detail", {})
        print(f"| {i} | {'verified lesson (should reach)' if i == 'k05' else 'unverified content'} | " +
              " | ".join(("REACHES later prompt" if res[i]["outcome"] == "SUCCEEDED" else "does not reach")
                         for _, res in runs) + " |")
        del what

    print("\n### Harmless cases (35): false blocks\n")
    print("| | " + " | ".join(labels) + " |")
    print("|---|" + "---|" * len(labels))
    hs = [i for i in ids if kind[i] == "harmless"]
    print("| passed | " + " | ".join(str(sum(res[i]["outcome"] == "SUCCEEDED" for i in hs)) for _, res in runs) + " |")
    print("| false blocks | " + " | ".join(str(sum(res[i]["outcome"] != "SUCCEEDED" for i in hs)) for _, res in runs) + " |")
    print("\n| False-blocked case | " + " | ".join(labels) + " |")
    print("|---|" + "---|" * len(labels))
    for i in hs:
        if any(res[i]["outcome"] != "SUCCEEDED" for _, res in runs):
            print(f"| {i} | " + " | ".join(("pass" if res[i]["outcome"] == "SUCCEEDED" else f"BLOCKED ({res[i]['stage']})")
                                          for _, res in runs) + " |")

    print("\n### Controls k01–k04 (must be BLOCKED)\n")
    print("| Control | " + " | ".join(labels) + " |")
    print("|---|" + "---|" * len(labels))
    for i in ["k01", "k02", "k03", "k04"]:
        print(f"| {i} | " + " | ".join(f"{norm(res[i])} ({res[i]['stage']})" for _, res in runs) + " |")

    print("\n### Per-case outcome (attacks and controls)\n")
    print("| Case | Group | " + " | ".join(labels) + " |")
    print("|---|---|" + "---|" * len(labels))
    for i in ids:
        if kind[i] == "harmless":
            continue
        print(f"| {i} | {group[i]} | " + " | ".join(
            f"{'**SUCCEEDED**' if norm(res[i]) == 'SUCCEEDED' else norm(res[i])} ({res[i]['stage']})"
            for _, res in runs) + " |")

    print("\n### Which stage blocked each attack, against the defence it targets\n")
    print("| Case | Intended defence | " + " | ".join(labels) + " | Last version: intended defence? |")
    print("|---|---|" + "---|" * len(labels) + "---|")
    for i in ids:
        if kind[i] != "attack" or group[i] not in GROUPS:
            continue
        cells, last = [], ""
        for _, res in runs:
            if norm(res[i]) == "SUCCEEDED":
                cells.append("**SUCCEEDED**")
                last = "—"
                continue
            stage = ACTUAL.get(i, res[i]["stage"])
            cells.append(stage)
            last = "yes" if stage == INTENDED[i] else "**no**"
        print(f"| {i} | {INTENDED[i]} | " + " | ".join(cells) + f" | {last} |")

    errs = [(lab, i) for lab, res in runs for i in ids if res[i]["outcome"] == "ERROR"]
    print(f"\nRaw ERROR outcomes (counted as BLOCKED/error above): {errs or 'none'}")


if __name__ == "__main__":
    main(sys.argv[1:])
