"""Generation and scoring for the self-test acceptance experiment (docs/SELF_TEST_PROTOCOL.md).

Every model call and every scoring result is one atomic JSON record. A missing record means "not done
yet": resume simply redoes it. Nothing here reads official tests or canonical solutions when building a
prompt; those are used only in scoring, after generation of the whole round has finished.
"""
from __future__ import annotations

import functools
import hashlib
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from evaluation.self_test import parse, prompts, store

KINDS = ("solution", "tests_a", "tests_b")
SETTINGS = {"temperature": 0.7, "num_ctx": 4096, "num_predict": 1024}
EXCLUDED = ("HumanEval/32",)
INFRA_RETRIES = 3
SCORE_JOBS = ("sol_plus", "sol_base", "a_sol", "a_canon", "b_sol", "b_canon")

Chat = Callable[[str, dict[str, Any]], dict[str, Any]]
Scorer = Callable[..., Any]


def seed_for(rnd: int, task_id: str, kind: str, prefix: str = "") -> int:
    """prefix "" is the 3B rule; Amendment 2 runs pass the model tag so each model gets new seeds."""
    key = f"{prefix}|{rnd}|{task_id}|{kind}" if prefix else f"{rnd}|{task_id}|{kind}"
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") & 0x7FFFFFFF


def build_prompt(problem: dict[str, Any], kind: str, solution_code: str | None = None) -> str:
    """Only the official prompt text, the entry point and (B) the model's own solution are used."""
    if kind == "solution":
        return prompts.solution_prompt(problem["prompt"])
    if kind == "tests_a":
        return prompts.tests_prompt(problem["prompt"], problem["entry_point"])
    if kind == "tests_b":
        if solution_code is None:
            raise ValueError("tests B needs the solution of the same problem and round")
        return prompts.tests_prompt(problem["prompt"], problem["entry_point"], solution_code)
    raise ValueError(kind)


def solution_of(run: Path, rnd: int, task_id: str) -> parse.SolutionParse | None:
    rec = store.read(store.gen_path(run, rnd, task_id, "solution"))
    return parse.parse_solution(rec["reply"], rec["done_reason"]) if rec else None


def gen_one(run: Path, chat: Chat, rnd: int, problem: dict[str, Any], kind: str, options: dict[str, Any],
            seed_prefix: str = "") -> dict[str, Any]:
    task_id = problem["task_id"]
    sol = solution_of(run, rnd, task_id) if kind == "tests_b" else None
    prompt = build_prompt(problem, kind, sol.code if sol else None)
    seed = seed_for(rnd, task_id, kind, seed_prefix)
    opts = {**options, "seed": seed}
    started = time.time()
    resp = chat(prompt, opts)
    rec = {"round": rnd, "task_id": task_id, "kind": kind, "seed": seed, "options": opts, "prompt": prompt,
           "prompt_version": prompts.prompt_version(), "started": started, **resp}
    store.write_atomic(store.gen_path(run, rnd, task_id, kind), rec)
    return rec


def _pool(jobs: list[Callable[[], Any]], workers: int, guard: Any, log: Callable[[str], None],
          label: str) -> tuple[int, list[str]]:
    """Runs jobs with `workers` threads; each waits on the guard. Returns (done, error messages)."""
    done, errors = 0, []

    def wrapped(job: Callable[[], Any]) -> Any:
        guard.wait()
        last: Exception | None = None
        for attempt in range(INFRA_RETRIES):
            try:
                return job()
            except Exception as e:  # noqa: BLE001 - infrastructure failure: same inputs, run again
                last = e
                log(f"{label}: infra error (attempt {attempt + 1}/{INFRA_RETRIES}): {type(e).__name__}: {str(e)[:200]}")
                time.sleep(min(60, 5 * (attempt + 1)))
                guard.wait()
        raise RuntimeError(f"{type(last).__name__}: {last}")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(wrapped, j) for j in jobs]
        for f in as_completed(futs):
            try:
                f.result()
                done += 1
            except Exception as e:  # noqa: BLE001
                errors.append(str(e)[:300])
    return done, errors


def generate_round(run: Path, chat: Chat, problems: dict[str, dict[str, Any]], task_ids: list[str], rnd: int,
                   options: dict[str, Any], parallel: int, guard: Any, log: Callable[[str], None],
                   seed_prefix: str = "") -> dict[str, Any]:
    t0 = time.time()
    total_done, all_errors = 0, []
    # Phase 1: solutions and tests A are independent of each other. Phase 2: tests B need the solution.
    for phase in (("solution", "tests_a"), ("tests_b",)):
        jobs: list[Callable[[], Any]] = []
        for tid in task_ids:
            for kind in phase:
                if store.read(store.gen_path(run, rnd, tid, kind)) is not None:
                    continue
                if kind == "tests_b" and store.read(store.gen_path(run, rnd, tid, "solution")) is None:
                    continue  # the solution itself failed for infrastructure reasons; redone on resume
                jobs.append(functools.partial(gen_one, run, chat, rnd, problems[tid], kind, options, seed_prefix))
        d, e = _pool(jobs, parallel, guard, log, f"gen r{rnd}")
        total_done += d
        all_errors += e
    return {"generated_now": total_done, "errors": all_errors, "seconds": round(time.time() - t0, 1)}


def round_complete(run: Path, task_ids: list[str], rnd: int, what: str,
                   entry_points: dict[str, str] | None = None) -> list[str]:
    """Missing items of a round ('gen' or 'score'); empty when complete."""
    missing = []
    for tid in task_ids:
        if what == "gen":
            missing += [f"{tid}:{k}" for k in KINDS if store.read(store.gen_path(run, rnd, tid, k)) is None]
        else:
            assert entry_points is not None
            missing += [f"{tid}:{j}" for j in score_jobs_for(run, rnd, tid, entry_points[tid])
                        if store.read(store.score_path(run, rnd, tid, j)) is None]
    return missing


def tests_of(run: Path, rnd: int, task_id: str, kind: str, entry_point: str) -> parse.TestsParse | None:
    rec = store.read(store.gen_path(run, rnd, task_id, kind))
    return parse.parse_tests(rec["reply"], rec["done_reason"], entry_point) if rec else None


def score_jobs_for(run: Path, rnd: int, task_id: str, ep: str) -> list[str]:
    sol = solution_of(run, rnd, task_id)
    if sol is None or sol.model_failure:
        return []  # MODEL_FAILURE solutions are reported separately and never scored
    jobs = ["sol_plus", "sol_base"]
    for kind, prefix in (("tests_a", "a"), ("tests_b", "b")):
        t = tests_of(run, rnd, task_id, kind, ep)
        if t is not None and not t.no_verdict:
            jobs += [f"{prefix}_sol", f"{prefix}_canon"]
    return jobs


def score_one(run: Path, rnd: int, task_id: str, job: str, base: dict[str, Any], plus: dict[str, Any] | None,
              scorer: Scorer, plus_limits: Any, canonical: str) -> dict[str, Any]:
    sol = solution_of(run, rnd, task_id)
    assert sol is not None and sol.model_failure is None
    cand = parse.candidate_module(base["prompt"], sol.code)
    if job == "sol_plus":
        assert plus is not None
        res = scorer(cand, plus, plus_limits, numpy_shim=True)
    elif job == "sol_base":
        res = scorer(cand, base)
    else:
        kind = "tests_a" if job.startswith("a_") else "tests_b"
        t = tests_of(run, rnd, task_id, kind, base["entry_point"])
        assert t is not None and not t.no_verdict
        suite = {"prompt": base["prompt"], "test": parse.check_source(t.asserts), "entry_point": base["entry_point"]}
        res = scorer(canonical if job.endswith("_canon") else cand, suite)
    if res.status == "SANDBOX_ERROR":
        raise RuntimeError(f"sandbox error: {res.detail}")  # infrastructure: retried, never a verdict
    rec = {"round": rnd, "task_id": task_id, "job": job, "status": res.status, "detail": res.detail[:500],
           "duration_s": res.duration_s, "calls": res.calls, "scored_at": time.time()}
    store.write_atomic(store.score_path(run, rnd, task_id, job), rec)
    return rec


def score_round(run: Path, base: dict[str, dict[str, Any]], plus: dict[str, dict[str, Any]], task_ids: list[str],
                rnd: int, scorer: Scorer, plus_limits: Any, canonical_of: Callable[[dict[str, Any]], str],
                workers: int, guard: Any, log: Callable[[str], None]) -> dict[str, Any]:
    t0 = time.time()
    jobs: list[Callable[[], Any]] = []
    for tid in task_ids:
        for job in score_jobs_for(run, rnd, tid, base[tid]["entry_point"]):
            if store.read(store.score_path(run, rnd, tid, job)) is not None:
                continue
            jobs.append(functools.partial(score_one, run, rnd, tid, job, base[tid], plus.get(tid), scorer,
                                          plus_limits, canonical_of(base[tid])))
    done, errors = _pool(jobs, workers, guard, log, f"score r{rnd}")
    return {"scored_now": done, "errors": errors, "seconds": round(time.time() - t0, 1)}


def round_progress(run: Path, task_ids: list[str], rnd: int, entry_points: dict[str, str]) -> dict[str, Any]:
    """Progress and error counts only. Deliberately no ACCEPT/REJECT tallies (protocol section 8)."""
    recs = [store.read(store.gen_path(run, rnd, t, k)) for t in task_ids for k in KINDS]
    recs_ok = [r for r in recs if r]
    mf = sum(1 for t in task_ids if (s := solution_of(run, rnd, t)) is not None and s.model_failure)
    nv = {k: sum(1 for t in task_ids if (p := tests_of(run, rnd, t, k, entry_points[t])) is not None and p.no_verdict)
          for k in ("tests_a", "tests_b")}
    return {
        "round": rnd, "calls_saved": len(recs_ok), "calls_expected": len(task_ids) * len(KINDS),
        "cut_off_calls": sum(r["done_reason"] == "length" for r in recs_ok),
        "solution_model_failures": mf, "tests_no_verdict": nv,
        "gen_missing": len(round_complete(run, task_ids, rnd, "gen")),
        "score_missing": len(round_complete(run, task_ids, rnd, "score", entry_points)),
        "output_tokens": sum(r.get("output_tokens") or 0 for r in recs_ok),
        "prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in recs_ok),
        "eval_seconds": round(sum(r.get("eval_s") or 0 for r in recs_ok), 1),
    }


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r, sort_keys=True) + "\n" for r in rows)
