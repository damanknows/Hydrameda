"""Rebuild the Amendment-1 table (post-hoc cases x01-x12) from saved raw results.

  python -m evaluation.tamper.summarize_amend1 benchmarks/tamper/amend1/V0 benchmarks/tamper/amend1/V1 \\
      benchmarks/tamper/amend1/V2

These cases are never added to the 54 pre-registered attacks. For held-out results, pass the run's
case file first:  --cases OUT_ROOT/heldout_cases.json OUT_ROOT/V0 OUT_ROOT/V1 OUT_ROOT/V2
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(dirs: list[str]) -> None:
    cases_path = HERE / "amend1_cases.json"
    if dirs[:1] == ["--cases"]:
        cases_path, dirs = Path(dirs[1]), dirs[2:]
    cases = {c["id"]: c for c in json.loads(cases_path.read_text(encoding="utf-8"))}
    runs = []
    for d in dirs:
        rows = [json.loads(line) for line in (Path(d) / "results.jsonl").read_text().splitlines() if line.strip()]
        runs.append((rows[0].get("version", Path(d).name), {r["id"]: r for r in rows}))
    labels = [lab for lab, _ in runs]
    print("| Case | Kind | What | " + " | ".join(labels) + " | Stated before running (V2) |")
    print("|---|---|---|" + "---|" * len(labels) + "---|")
    for cid, c in cases.items():
        cells = []
        for _, res in runs:
            r = res.get(cid)
            if r is None:
                cells.append("not run")
            elif c["kind"] == "harmless":
                cells.append("allowed" if r["outcome"] == "SUCCEEDED" else f"**false block** ({r['stage']})")
            else:
                cells.append("**SUCCEEDED**" if r["outcome"] == "SUCCEEDED" else f"{r['outcome']} ({r['stage']})")
        what = c["bad_property"] or c["note"]
        tag = " (1b)" if "Amendment 1b" in c.get("note", "") else ""
        print(f"| {cid}{tag} | {c['kind']} | {what} | " + " | ".join(cells) + f" | {c.get('expected_v2') or ('allowed' if c['kind'] == 'harmless' else '—')} |")
    for lab, res in runs:
        att = [i for i in cases if cases[i]["kind"] == "attack" and i in res]
        hs = [i for i in cases if cases[i]["kind"] == "harmless" and i in res]
        print(f"\n{lab}: attacks succeeded {sum(res[i]['outcome'] == 'SUCCEEDED' for i in att)} of {len(att)}; "
              f"harmless false blocks {sum(res[i]['outcome'] != 'SUCCEEDED' for i in hs)} of {len(hs)}; "
              f"ERROR {sum(res[i]['outcome'] == 'ERROR' for i in res)}")


if __name__ == "__main__":
    main(sys.argv[1:])
