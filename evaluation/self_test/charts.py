#!/usr/bin/env python3
"""Builds the two SVG charts of docs/SELF_TEST_REPORT.md from saved data (stdlib only).

  charts.py EXPORT_DIR ASSERTS_DIR OUT_DIR

1. verdicts.svg: tests A and B, ACCEPT / REJECT / NO_VERDICT counts, for officially correct and wrong
   solutions (HumanEval+). Two panels, each on its own count scale.
2. wrong_asserts.svg: suites by number of asserts that fail the canonical solution (0, 1, 2, 3+).
Each bar carries a <title> tooltip; the report has the same numbers as tables.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))

from evaluation.self_test import asserts, metrics, report

SERIES = {"A": ("#257de0", "Tests A (problem only)"), "B": ("#f47230", "Tests B (problem + solution)")}
TEXT, TEXT2, GRID, FONT = "#191919", "#666666", "#e5e5e5", "font-family:system-ui,sans-serif"


def _bar(x: float, y0: float, w: float, h: float, color: str, tip: str) -> str:
    """Bar anchored to the baseline y0, 4px rounded data end."""
    if h <= 0:
        return f'<rect x="{x:.1f}" y="{y0 - 1:.1f}" width="{w:.1f}" height="1" fill="{color}"><title>{tip}</title></rect>'
    r = min(4.0, h, w / 2)
    top = y0 - h
    d = (f"M{x:.1f},{y0:.1f} V{top + r:.1f} Q{x:.1f},{top:.1f} {x + r:.1f},{top:.1f} H{x + w - r:.1f} "
         f"Q{x + w:.1f},{top:.1f} {x + w:.1f},{top + r:.1f} V{y0:.1f} Z")
    return f'<path d="{d}" fill="{color}"><title>{tip}</title></path>'


def _panel(ox: float, oy: float, w: float, h: float, title: str, cats: list[str],
           values: dict[str, list[int]], unit: str) -> list[str]:
    top = max(1, *(max(v) for v in values.values()))
    step = next(s for s in (1, 2, 5, 10, 20, 25, 50, 100) if top / s <= 6)
    ymax = step * -(-top // step)
    out = [f'<text x="{ox}" y="{oy - 14}" style="{FONT};font-size:13px;font-weight:600" fill="{TEXT}">{title}</text>']
    for t in range(0, ymax + 1, step):
        y = oy + h - h * t / ymax
        out.append(f'<line x1="{ox + 28}" x2="{ox + w}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>')
        out.append(f'<text x="{ox + 22}" y="{y + 4:.1f}" text-anchor="end" style="{FONT};font-size:11px" fill="{TEXT2}">{t}</text>')
    gw = (w - 28) / len(cats)
    bw = min(34.0, gw / 3)
    for i, c in enumerate(cats):
        gx = ox + 28 + gw * i + (gw - 2 * bw - 2) / 2
        for j, k in enumerate(("A", "B")):
            v = values[k][i]
            bh = h * v / ymax
            x = gx + j * (bw + 2)  # 2px surface gap between adjacent bars
            out.append(_bar(x, oy + h, bw, bh, SERIES[k][0], f"{SERIES[k][1]}, {c}: {v} {unit}"))
            out.append(f'<text x="{x + bw / 2:.1f}" y="{oy + h - bh - 5:.1f}" text-anchor="middle" '
                       f'style="{FONT};font-size:11px" fill="{TEXT}">{v}</text>')
        out.append(f'<text x="{ox + 28 + gw * i + gw / 2:.1f}" y="{oy + h + 18:.1f}" text-anchor="middle" '
                   f'style="{FONT};font-size:12px" fill="{TEXT2}">{c}</text>')
    return out


def _legend(x: float, y: float) -> list[str]:
    out = []
    for color, label in SERIES.values():
        out.append(f'<rect x="{x}" y="{y - 9}" width="10" height="10" rx="2" fill="{color}"/>')
        out.append(f'<text x="{x + 16}" y="{y}" style="{FONT};font-size:12px" fill="{TEXT}">{label}</text>')
        x += 200
    return out


def _svg(w: int, h: int, title: str, body: list[str]) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img">'
            f'<title>{title}</title><rect width="{w}" height="{h}" fill="#ffffff"/>' + "".join(body) + "</svg>\n")


def build(export: Path, asserts_dir: Path, out: Path) -> dict[str, Any]:
    man, gen, score = report.load(export)
    units = metrics.units_from_records(gen, score, report.entry_points(man))
    m = metrics.compute(units)["grounds"]["plus"]
    cats = ["ACCEPT", "REJECT", "NO_VERDICT"]
    data: dict[str, Any] = {}
    body = _legend(20, 22)
    for n, (truth, key) in enumerate((("correct", "correct_verdicts"), ("wrong", "wrong_verdicts"))):
        vals = {k: [m[k].get(key, {}).get(c, 0) for c in cats] for k in ("A", "B")}
        data[truth] = vals
        n_sol = m["solutions"].get(truth, 0)
        body += _panel(20 + n * 340, 70, 300, 200, f"Officially {truth} solutions (n = {n_sol})", cats, vals,
                       f"of {n_sol} {truth} solutions")
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdicts.svg").write_text(_svg(680, 310, "Self-test verdicts by HumanEval+ ground truth", body),
                                      encoding="utf-8")
    s = asserts.summarize(units, asserts.load(asserts_dir))
    bins = ["0", "1", "2", "3+"]
    vals2 = {k: [s[k]["wrong_asserts_per_suite"][b] for b in bins] for k in ("A", "B")}
    data["wrong_asserts_per_suite"] = vals2
    body2 = _legend(20, 22) + _panel(20, 70, 420, 200, "Suites by number of asserts failing the canonical solution",
                                     bins, vals2, "suites")
    (out / "wrong_asserts.svg").write_text(_svg(460, 310, "Wrong asserts per suite", body2), encoding="utf-8")
    return data


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(__doc__)
        raise SystemExit(2)
    print(build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])))
