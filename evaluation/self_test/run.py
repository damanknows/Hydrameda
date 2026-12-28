#!/usr/bin/env python3
"""Controller for the self-test acceptance experiment (docs/SELF_TEST_PROTOCOL.md).

  run.py --out RUN_DIR --threads T --parallel N --score-parallel M [--max-hours H]   start
  run.py --out RUN_DIR --resume                                                       continue

Per round: generate every call, then score the round (never both at once), then write
rounds/rN.json with progress and error counts only. Stopping happens only at a round boundary: after
--max-hours of wall time, or when RUN_DIR/STOP exists. RUN_DIR/PAUSE pauses before the next call or
scoring job. A resume checks that the commit, prompt version and model digest are unchanged.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE_ROOT))

from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_SHA256,
    HUMANEVAL_SHA256,
    canonical_code,
    load_problems,
    plus_limits,
    score_code,
)
from evaluation.self_test import experiment, guards, prompts, store
from evaluation.self_test.ollama_client import Ollama
from evaluation.self_test.toy_problems import TOYS

DATASET = CODE_ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"
PLUS_DATASET = CODE_ROOT / "benchmarks" / "official" / "humanevalplus" / "HumanEvalPlus-OriginFmt.jsonl.gz"
DEFAULT_MODEL = "qwen2.5-coder:3b"
DEFAULT_BASE = "http://127.0.0.1:11434"


def git_state(allow_dirty: bool) -> dict[str, Any]:
    head = subprocess.run(["git", "-C", str(CODE_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(CODE_ROOT), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, text=True, check=True).stdout.strip()
    if dirty and not allow_dirty:
        raise SystemExit("refusing to run: tracked files are modified; commit so the run is frozen")
    return {"commit": head, "dirty": bool(dirty)}


def material(toy: bool) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    if toy:
        return TOYS, TOYS, list(TOYS)
    base = load_problems(DATASET, HUMANEVAL_SHA256)
    plus = load_problems(PLUS_DATASET, HUMANEVAL_PLUS_SHA256)
    ids = sorted((t for t in base if t not in experiment.EXCLUDED), key=lambda t: int(t.split("/")[1]))
    return base, plus, ids


class Log:
    def __init__(self, path: Path):
        self.path = path

    def __call__(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def main(argv: list[str] | None = None, chat: experiment.Chat | None = None,
         scorer: experiment.Scorer | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--seed-prefix-model", action="store_true",
                    help="Amendment 2: prefix every seed with the model tag (new seeds per model)")
    ap.add_argument("--threads", type=int, default=None, help="Ollama num_thread per request")
    ap.add_argument("--parallel", type=int, default=1, help="concurrent generation requests")
    ap.add_argument("--score-parallel", type=int, default=4, help="concurrent scoring sandboxes")
    ap.add_argument("--max-hours", type=float, default=None, help="stop at the first round end after this")
    ap.add_argument("--toy", action="store_true", help="toy problems only (prompt development, speed test)")
    ap.add_argument("--allow-dirty", action="store_true", help="development and tests only")
    ap.add_argument("--allow-in-repo", action="store_true", help="tests only")
    args = ap.parse_args(argv)

    run = Path(args.out).resolve()
    if run.is_relative_to(CODE_ROOT) and not args.allow_in_repo:
        raise SystemExit("run directory must be outside the repository")
    mpath = run / "manifest.json"
    client = None
    if args.resume:
        man = json.loads(mpath.read_text(encoding="utf-8"))
        now = git_state(args.allow_dirty or man["code"]["dirty"])
        if now["commit"] != man["code"]["commit"]:
            raise SystemExit(f"resume refused: HEAD {now['commit']} != frozen {man['code']['commit']}")
        if prompts.prompt_version() != man["prompt_version"]:
            raise SystemExit("resume refused: prompt templates changed")
        if chat is None:
            client = Ollama(man["model"]["base"], man["model"]["tag"])
            if client.info()["digest"] != man["model"]["digest"]:
                raise SystemExit("resume refused: model digest changed")
    else:
        if run.exists():
            raise SystemExit(f"{run} exists; use --resume or a new directory")
        info: dict[str, Any] = {"tag": args.model, "digest": "fake", "base": args.base}
        if chat is None:
            client = Ollama(args.base, args.model)
            info = client.info()
        _, _, ids = material(args.toy)
        options = dict(experiment.SETTINGS)
        if args.threads:
            options["num_thread"] = args.threads
        prefix = args.model if args.seed_prefix_model else ""
        rule = "sha256(f'{round}|{task_id}|{kind}')[:4] & 0x7fffffff"
        run.mkdir(parents=True)
        man = {"created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "code": git_state(args.allow_dirty),
               "protocol": "docs/SELF_TEST_PROTOCOL.md", "prompt_version": prompts.prompt_version(),
               "model": info, "options": options, "seed_prefix": prefix,
               "seed_rule": rule.replace("f'{round}", f"f'{prefix}|{{round}}") if prefix else rule,
               "parallel": args.parallel, "score_parallel": args.score_parallel, "rounds": args.rounds,
               "max_hours": args.max_hours, "toy": args.toy, "task_ids": ids, "excluded": list(experiment.EXCLUDED),
               "datasets": {"humaneval": HUMANEVAL_SHA256, "humanevalplus": HUMANEVAL_PLUS_SHA256},
               "hardware": {**guards.snapshot(), "physical_cores": guards.physical_cores()}}
        store.write_atomic(mpath, man)
    if chat is None:
        assert client is not None
        chat = client.chat
    scorer = scorer or score_code
    base, plus, _ = material(man["toy"])
    ids = man["task_ids"]
    eps = {t: base[t]["entry_point"] for t in ids}
    log = Log(run / "run.log")
    guard = guards.Guard(run, log)
    started = time.time()
    log(f"start: rounds {man['rounds']}, parallel {man['parallel']}, score_parallel {man['score_parallel']}, "
        f"options {man['options']}")
    for rnd in range(1, man["rounds"] + 1):
        rfile = run / "rounds" / f"r{rnd}.json"
        if store.read(rfile) is not None:
            continue
        for _ in range(3):  # passes over missing generation items (infrastructure failures only)
            g = experiment.generate_round(run, chat, base, ids, rnd, man["options"], man["parallel"], guard, log,
                                         man.get("seed_prefix", ""))
            log(f"r{rnd} generation: {g['generated_now']} calls in {g['seconds']} s, {len(g['errors'])} errors")
            if not experiment.round_complete(run, ids, rnd, "gen"):
                break
        missing_gen = experiment.round_complete(run, ids, rnd, "gen")
        if missing_gen:
            log(f"r{rnd}: {len(missing_gen)} calls still missing after 3 passes; stopping (resume later)")
            return 2
        for _ in range(3):
            s = experiment.score_round(run, base, plus, ids, rnd, scorer, plus_limits(), canonical_code,
                                       man["score_parallel"], guard, log)
            log(f"r{rnd} scoring: {s['scored_now']} jobs in {s['seconds']} s, {len(s['errors'])} errors")
            if not experiment.round_complete(run, ids, rnd, "score", eps):
                break
        missing_score = experiment.round_complete(run, ids, rnd, "score", eps)
        if missing_score:
            log(f"r{rnd}: {len(missing_score)} scoring jobs still missing; stopping (resume later)")
            return 2
        prog = experiment.round_progress(run, ids, rnd, eps)
        prog["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        store.write_atomic(rfile, prog)
        log(f"r{rnd} complete: {json.dumps(prog)}")
        hours = (time.time() - started) / 3600
        if rnd < man["rounds"] and ((run / "STOP").exists() or (man["max_hours"] and hours >= man["max_hours"])):
            log(f"stopping after round {rnd} ({hours:.2f} h; STOP file or time limit)")
            return 0
    log("all rounds complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
