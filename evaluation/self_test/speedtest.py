#!/usr/bin/env python3
"""Throughput test on the toy problems only (protocol section 9).

  speedtest.py --base URL --threads 8 12 --parallel 1 2 4 --out FILE.json

For every (threads, parallel) pair, sends the 10 toy prompts (solution and tests A of each toy) with the
experiment's settings, `parallel` at a time. Records total output tokens per wall second, per-request
latency, peak swap growth, minimum available RAM and peak CPU temperature.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.self_test import experiment, guards
from evaluation.self_test.ollama_client import Ollama
from evaluation.self_test.toy_problems import TOYS


def one_config(client: Ollama, threads: int, parallel: int) -> dict[str, Any]:
    jobs = [(t, k) for t in TOYS for k in ("solution", "tests_a")]
    opts = {**experiment.SETTINGS, "num_thread": threads}
    client.chat("Reply with: ok", {**opts, "seed": 1, "num_predict": 4})  # load with these options first
    swap0, peak = guards.swap_used_kib(), {"swap_growth_kib": 0, "min_avail_kib": 1 << 60, "max_temp_c": 0.0}
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            peak["swap_growth_kib"] = max(peak["swap_growth_kib"], guards.swap_used_kib() - swap0)
            peak["min_avail_kib"] = min(peak["min_avail_kib"], guards.meminfo()["MemAvailable"])
            t, _ = guards.cpu_temps()
            peak["max_temp_c"] = max(peak["max_temp_c"], t or 0.0)
            time.sleep(1)

    w = threading.Thread(target=watch, daemon=True)
    w.start()
    t0 = time.time()

    def call(job: tuple[str, str]) -> dict[str, Any]:
        tid, kind = job
        return client.chat(experiment.build_prompt(TOYS[tid], kind), {**opts, "seed": experiment.seed_for(0, tid, kind)})

    with ThreadPoolExecutor(max_workers=parallel) as ex:
        res = list(ex.map(call, jobs))
    wall = time.time() - t0
    stop.set()
    w.join()
    out_tok = sum(r["output_tokens"] or 0 for r in res)
    return {"threads": threads, "parallel": parallel, "requests": len(res), "wall_s": round(wall, 1),
            "output_tokens": out_tok, "prompt_tokens": sum(r["prompt_tokens"] or 0 for r in res),
            "output_tokens_per_s": round(out_tok / wall, 2),
            "mean_request_s": round(sum(r["wall_s"] for r in res) / len(res), 1), **peak}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:11434")
    ap.add_argument("--model", default="qwen2.5-coder:3b")
    ap.add_argument("--threads", type=int, nargs="+", required=True)
    ap.add_argument("--parallel", type=int, nargs="+", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    client = Ollama(a.base, a.model, timeout_s=1800)
    rows = []
    for th in a.threads:
        for p in a.parallel:
            r = one_config(client, th, p)
            print(json.dumps(r), flush=True)
            rows.append(r)
    Path(a.out).write_text(json.dumps({"base": a.base, "model": client.info(), "hardware": guards.snapshot(),
                                       "results": rows}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
