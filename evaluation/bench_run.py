#!/usr/bin/env python3
"""HumanEval benchmark orchestrator: Hydrameda pipeline vs. one-shot baseline, official scoring.

Replaces stdout grepping (evaluate_benchmark.py) with structured results read from the final
graph state by evaluation/bench_driver.py. See docs/EXPERIMENT_PROTOCOL.md.

Order per (task, mode): fresh task directory -> driver process (model calls, Hydrameda verdict)
-> driver exits -> official tests run here, in the Docker sandbox -> one line in results.jsonl.
Official results are never written into a task directory or passed to a later task.

Outcomes:
  SCORED       a verdict exists (Hydrameda mode) / code was produced or not (baseline) and the
               official scorer ran
  INFRA_ERROR  rate limit, timeout, API/auth error, verifier infrastructure failure, driver crash
               or timeout; never counted as wrong code; re-run with --retry-infra
  BUDGET_STOP  the spending cap refused a call; the run stops
  CONFIG_STOP  a call asked for another model or endpoint than the pinned one; the run stops
  MODEL_FAILURE the pipeline crashed on the model's own output (empty/unparsable); no verdict,
               never retried, reported separately from INFRA_ERROR

Local model (separate experiment, never pooled with cloud results; protocol section 13):
  bench_run.py --out RUN_DIR --model ollama_chat/qwen2.5-coder-3b-32k --cap-usd 0.01 --sample 10
  Only the loopback Ollama endpoint is reachable through the meter, no provider key is passed to
  the task process, and model digest, quantization, context size and hardware are recorded.

Usage:
  bench_run.py --out RUN_DIR --model cerebras/gpt-oss-120b --cap-usd 1 --sample 10 --seed 20261226
  bench_run.py --out RUN_DIR --resume [--retry-infra]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CODE_ROOT = HERE.parent
sys.path.insert(0, str(CODE_ROOT))

from evaluation.bench_meter import LOCAL_MAX_CONTEXT, PRICES, Ledger
from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_INVALID,
    HUMANEVAL_PLUS_SHA256,
    HUMANEVAL_SHA256,
    load_problems,
    plus_limits,
    score_code,
)

DATASET = CODE_ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"
PLUS_DATASET = CODE_ROOT / "benchmarks" / "official" / "humanevalplus" / "HumanEvalPlus-OriginFmt.jsonl.gz"
MODES = ("hydrameda", "baseline")
DEFAULT_SETTINGS = {"temperature": 0.1, "timeout": 120.0}
# CPU-only local inference measured 9-12 output tokens/s (2026-12-27); the 8192-token coder call
# timed out under a flat 900 s limit. Per-call timeout = 300 s + max_tokens / 5 tokens/s
# (4096 -> 1119 s, 8192 -> 1938 s). Per task: architect + coder + 3 repairs at that bound ~ 2.5 h.
LOCAL_SETTINGS = {"temperature": 0.1, "timeout": 300.0, "min_output_tokens_per_s": 5.0, "seed": 20261226}
DRIVER_TIMEOUT_S = 1800
LOCAL_DRIVER_TIMEOUT_S = 10800
ENV_PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "USER", "LOGNAME", "DOCKER_HOST", "XDG_RUNTIME_DIR")


def git_commit(allow_dirty: bool) -> dict[str, Any]:
    head = subprocess.run(["git", "-C", str(CODE_ROOT), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(CODE_ROOT), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, text=True, check=True).stdout.strip()
    if dirty and not allow_dirty:
        raise SystemExit("refusing to run: tracked files are modified; commit first so the run is frozen")
    return {"commit": head, "dirty": bool(dirty)}


def select_tasks(problems: dict[str, Any], sample: int, seed: int) -> list[str]:
    ids = sorted(problems, key=lambda t: int(t.split("/")[1]))
    if sample <= 0 or sample >= len(ids):
        return ids
    return sorted(random.Random(seed).sample(ids, sample), key=lambda t: int(t.split("/")[1]))


def provider_key_env(model: str) -> str:
    return f"{model.split('/')[0].upper()}_API_KEY"


def is_local(model: str) -> bool:
    price = PRICES.get(model)
    return bool(price and price.local)


def _provider_key(model: str) -> tuple[str, str | None]:
    if is_local(model):
        return "", None  # a local run never reads or forwards any provider key
    name = provider_key_env(model)
    val = os.environ.get(name)
    if not val:
        env_file = CODE_ROOT / ".env"
        if env_file.exists():
            from dotenv import dotenv_values
            val = dotenv_values(env_file).get(name)
    return name, val


def task_env(unit: Path, model: str, key: tuple[str, str | None]) -> dict[str, str]:
    root = unit / "hroot"
    env = {k: os.environ[k] for k in ENV_PASSTHROUGH if k in os.environ}
    env.update({
        "HYDRAMEDA_ROOT": str(root),
        "OBSIDIAN_VAULT_PATH": str(unit / "vault"),
        "HYDRAMEDA_STATE_DB": str(root / "state.db"),
        "HYDRAMEDA_EXPERIENCE_STORE": str(root / "logs" / "experience_store.json"),
        "HYDRAMEDA_CODER_BACKEND": "llm",
        "HF_HUB_OFFLINE": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    for role in ("ARCHITECT", "PLANNER", "CODER", "REPAIRER", "REVIEWER",
                 "REPOSITORY_ANALYZER", "VERIFICATION_ANALYZER"):
        env[f"HYDRAMEDA_{role}_MODEL"] = model  # single entry -> no fallback chain
    if key[1] and not is_local(model):
        env[key[0]] = key[1]
    return env


def prepare_unit(unit: Path) -> None:
    """New, empty per-task world. The embedding model cache is linked read-mostly (weights only)."""
    unit.mkdir(parents=True)
    (unit / "hroot" / "logs").mkdir(parents=True)
    (unit / "vault").mkdir()
    cache = CODE_ROOT / ".fastembed_cache"
    if cache.is_dir():
        (unit / "hroot" / ".fastembed_cache").symlink_to(cache, target_is_directory=True)


def classify(result: dict[str, Any] | None, driver_note: str | None) -> tuple[str, str]:
    if result is None:
        return "INFRA_ERROR", driver_note or "driver produced no result"
    errors = (result.get("usage") or {}).get("errors") or []
    if "pin_violation" in errors:
        return "CONFIG_STOP", "a call asked for a model or endpoint other than the pinned one"
    if "budget" in errors:
        return "BUDGET_STOP", "spending cap refused a call"
    if errors:
        return "INFRA_ERROR", f"model call errors: {sorted(set(errors))}"
    if result.get("driver_error") and result.get("model_failure"):
        return "MODEL_FAILURE", f"model output: {result['model_failure'][:200]}"
    if result.get("infra_verifier"):
        return "INFRA_ERROR", "verifier infrastructure error"
    if result.get("driver_error"):
        return "INFRA_ERROR", f"driver error: {result['driver_error'][:200]}"
    return "SCORED", ""


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def mcnemar_exact(b: int, c: int) -> float | None:
    """Two-sided exact McNemar p-value from the discordant pair counts b, c."""
    n = b + c
    if n == 0:
        return None
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return round(min(1.0, 2 * p), 6)


def summarize(rows: list[dict[str, Any]], manifest: dict[str, Any], ledger: dict[str, Any]) -> dict[str, Any]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        latest[(r["mode"], r["task_id"])] = r
    out: dict[str, Any] = {"n_tasks": len(manifest["task_ids"]), "ledger": ledger, "modes": {}}
    for mode in manifest["modes"]:
        rs = [r for (m, _), r in latest.items() if m == mode]
        scored = [r for r in rs if r["outcome"] == "SCORED"]
        passed = sum(r["official_status"] == "PASS" for r in scored)
        m: dict[str, Any] = {
            "attempted": len(rs), "scored": len(scored),
            "infra_error": sum(r["outcome"] == "INFRA_ERROR" for r in rs),
            "model_failure": sum(r["outcome"] == "MODEL_FAILURE" for r in rs),
            "budget_stop": sum(r["outcome"] == "BUDGET_STOP" for r in rs),
            "config_stop": sum(r["outcome"] == "CONFIG_STOP" for r in rs),
            "output_truncated_calls": sum((r.get("usage") or {}).get("output_truncated_calls", 0) for r in rs),
            "prompt_truncation_suspect_calls": sum((r.get("usage") or {}).get("prompt_truncation_suspect_calls", 0)
                                                   for r in rs),
            "official_pass": passed, "official_pass_rate": round(passed / len(scored), 4) if scored else None,
            "official_pass_ci95": wilson(passed, len(scored)),
            "official_status_counts": {s: sum(r["official_status"] == s for r in scored)
                                       for s in sorted({r["official_status"] for r in scored})},
            "cost_usd": round(sum((r.get("usage") or {}).get("cost_usd", 0.0) for r in rs), 6),
            "prompt_tokens": sum((r.get("usage") or {}).get("prompt_tokens", 0) for r in rs),
            "completion_tokens": sum((r.get("usage") or {}).get("completion_tokens", 0) for r in rs),
            "elapsed_s": round(sum(r.get("elapsed_s") or 0 for r in rs), 1),
        }
        plus_rows = [r for r in scored if r.get("plus_status") not in (None, "SANDBOX_ERROR", "PLUS_INVALID")]
        m["plus_scored"] = len(plus_rows)
        m["plus_pass"] = sum(r["plus_status"] == "PASS" for r in plus_rows)
        m["plus_sandbox_error"] = sum(r.get("plus_status") == "SANDBOX_ERROR" for r in scored)
        m["plus_status_counts"] = {s: sum(r["plus_status"] == s for r in plus_rows)
                                   for s in sorted({r["plus_status"] for r in plus_rows})}
        if mode == "hydrameda":
            for key, rs_ in (("plus", plus_rows),):
                a_ = [r for r in rs_ if r["hydrameda_verdict"] == "ACCEPT"]
                j_ = [r for r in rs_ if r["hydrameda_verdict"] == "REJECT"]
                ta_ = sum(r[f"{key}_status"] == "PASS" for r in a_)
                fr_ = sum(r[f"{key}_status"] == "PASS" for r in j_)
                fa_, tr_ = len(a_) - ta_, len(j_) - fr_
                m[f"{key}_confusion"] = {"accept_pass": ta_, "accept_fail": fa_, "reject_pass": fr_, "reject_fail": tr_}
                m[f"{key}_false_accept_rate"] = round(fa_ / (fa_ + tr_), 4) if fa_ + tr_ else None
                m[f"{key}_false_accept_ci95"] = wilson(fa_, fa_ + tr_)
                m[f"{key}_false_reject_rate"] = round(fr_ / (fr_ + ta_), 4) if fr_ + ta_ else None
                m[f"{key}_false_reject_ci95"] = wilson(fr_, fr_ + ta_)
        if mode == "hydrameda":
            acc = [r for r in scored if r["hydrameda_verdict"] == "ACCEPT"]
            rej = [r for r in scored if r["hydrameda_verdict"] == "REJECT"]
            ta = sum(r["official_status"] == "PASS" for r in acc)
            fa = len(acc) - ta
            fr = sum(r["official_status"] == "PASS" for r in rej)
            tr = len(rej) - fr
            m["confusion"] = {"accept_pass": ta, "accept_fail": fa, "reject_pass": fr, "reject_fail": tr}
            # false accept rate: share of officially failing code that Hydrameda accepted
            m["false_accept_rate"] = round(fa / (fa + tr), 4) if fa + tr else None
            m["false_accept_ci95"] = wilson(fa, fa + tr)
            # false reject rate: share of officially passing code that Hydrameda rejected
            m["false_reject_rate"] = round(fr / (fr + ta), 4) if fr + ta else None
            m["false_reject_ci95"] = wilson(fr, fr + ta)
            m["accept_rate"] = round(len(acc) / len(scored), 4) if scored else None
            m["accepted_and_official_pass_rate"] = round(ta / len(scored), 4) if scored else None
            m["mean_repairs"] = round(sum(r["repair_count"] for r in scored) / len(scored), 3) if scored else None
        out["modes"][mode] = m
    if set(MODES) <= set(manifest["modes"]):
        both = [t for t in manifest["task_ids"]
                if all(latest.get((md, t), {}).get("outcome") == "SCORED" for md in MODES)]
        ok = {md: {t for t in both if latest[(md, t)]["official_status"] == "PASS"} for md in MODES}
        b = len(ok["hydrameda"] - ok["baseline"])
        c = len(ok["baseline"] - ok["hydrameda"])
        out["paired"] = {"tasks_scored_in_both": len(both), "hydrameda_only_pass": b,
                         "baseline_only_pass": c, "mcnemar_exact_p": mcnemar_exact(b, c)}
    return out


PROBE_MIN_TPM = 10_000 + 8_192  # a ~10K-token request plus its max_tokens output reservation


def probe(out: Path, model: str, ledger: Ledger, key: tuple[str, str | None], settings: dict[str, Any]) -> dict[str, Any]:
    """One tiny metered call (counted in the cap) to check the account accepts calls and its limits."""
    import litellm
    from evaluation.bench_meter import MeteredCompletion
    headers: dict[str, str] = {}

    def transport(**kw: Any) -> Any:
        resp = litellm.completion(**kw, api_key=key[1])
        hidden = getattr(resp, "_hidden_params", {}) or {}
        for h, v in (hidden.get("additional_headers") or {}).items():
            if "ratelimit" in h.lower():
                headers[h.lower()] = str(v)
        return resp

    meter = MeteredCompletion(transport, PRICES[model], ledger, settings, out / "probe_calls.jsonl")
    res: dict[str, Any] = {"ok": False, "headers": headers}
    try:
        meter(model=model, messages=[{"role": "user", "content": "Reply with: ok"}], max_tokens=16)
    except Exception as e:  # noqa: BLE001 - any probe failure stops the run before task spend
        res["error_kind"] = meter.records[-1].error_kind if meter.records else type(e).__name__
        res["error"] = str(e)[:300]
        return res
    tpm = [int(float(v)) for h, v in headers.items()
           if "limit" in h and "token" in h and "minute" in h and v.replace(".", "", 1).isdigit()]
    res["tokens_per_minute_limit"] = min(tpm) if tpm else None
    res["fits_10k_request"] = bool(tpm) and min(tpm) >= PROBE_MIN_TPM
    res["ok"] = res["fits_10k_request"]
    if not tpm:
        res["error"] = "provider returned no tokens-per-minute limit header; cannot confirm a 10K request fits"
    res["usage"] = meter.totals()
    return res


def _sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def hardware() -> dict[str, Any]:
    cpu = next((ln.split(":", 1)[1].strip() for ln in _sh(["lscpu"]).splitlines()
                if ln.startswith("Model name")), None)
    mem = next((ln.split()[1] for ln in Path("/proc/meminfo").read_text().splitlines()
                if ln.startswith("MemTotal")), None) if Path("/proc/meminfo").exists() else None
    gpus = [ln for ln in _sh(["lspci"]).splitlines() if any(k in ln for k in ("VGA", "3D", "Display"))]
    return {"cpu": cpu, "logical_cpus": os.cpu_count(), "mem_total_kib": int(mem) if mem else None,
            "gpus": gpus, "kernel": _sh(["uname", "-r"])}


def local_model_info(model: str, api_base: str) -> dict[str, Any]:
    """Digest, quantization and context size of the pinned Ollama tag, read from Ollama itself."""
    import urllib.request
    name = model.split("/", 1)[1]

    def get(path: str, body: dict[str, Any] | None = None) -> Any:
        req = urllib.request.Request(api_base + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    tags = {m["name"]: m for m in get("/api/tags").get("models", [])}
    tag = tags.get(name) or tags.get(f"{name}:latest")
    if tag is None:
        raise SystemExit(f"local model {name!r} is not installed in Ollama")
    show = get("/api/show", {"model": name})
    params = dict(ln.split(None, 1) for ln in (show.get("parameters") or "").splitlines() if ln.strip())
    trained = next((v for k, v in (show.get("model_info") or {}).items() if k.endswith(".context_length")), None)
    num_ctx = int(params["num_ctx"]) if "num_ctx" in params else None
    info = {"tag": tag["name"], "digest": tag.get("digest"), "size_bytes": tag.get("size"),
            "quantization": (show.get("details") or {}).get("quantization_level"),
            "parameter_size": (show.get("details") or {}).get("parameter_size"),
            "parent_model": (show.get("details") or {}).get("parent_model"),
            "num_ctx": num_ctx, "trained_context_length": trained,
            "ollama_version": get("/api/version").get("version"), "api_base": api_base}
    if num_ctx is None or num_ctx > LOCAL_MAX_CONTEXT or (trained and num_ctx > int(trained)):
        raise SystemExit(f"refusing local model: num_ctx {num_ctx} exceeds the {LOCAL_MAX_CONTEXT} "
                         f"(trained {trained}) context limit")
    return info


def run(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    if out.is_relative_to(CODE_ROOT) and not args.allow_in_repo:
        raise SystemExit("run directory must be outside the Hydrameda repository")
    problems = load_problems(args.dataset, args.dataset_sha256)
    # Secondary scorer only; never given to the driver (the model sees only the primary prompt).
    plus = load_problems(args.plus_dataset, HUMANEVAL_PLUS_SHA256) if args.plus_dataset else {}
    manifest_path = out / "manifest.json"
    if args.resume:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        now = git_commit(args.allow_dirty)
        if now["commit"] != manifest["hydrameda"]["commit"]:
            raise SystemExit(f"resume refused: HEAD {now['commit']} != frozen {manifest['hydrameda']['commit']}")
        if manifest.get("local_model") and not args.test_hooks:
            cur = local_model_info(manifest["model"], manifest["local_model"]["api_base"])
            if cur["digest"] != manifest["local_model"]["digest"]:
                raise SystemExit("resume refused: the local model digest changed since the run started")
    else:
        if out.exists():
            raise SystemExit(f"{out} exists; use --resume or a new directory")
        if args.model not in PRICES and not args.test_hooks:
            raise SystemExit(f"no verified price for {args.model!r}")
        price = PRICES.get(args.model)
        local = bool(price and price.local)
        local_info = (local_model_info(args.model, str(price.api_base))
                      if price and price.local and not args.test_hooks else None)
        out.mkdir(parents=True)
        manifest = {
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "hydrameda": git_commit(args.allow_dirty),
            "dataset": {"path": str(args.dataset), "sha256": hashlib.sha256(Path(args.dataset).read_bytes()).hexdigest()},
            "model": args.model, "price": price.__dict__ if price else "test-hooks",
            "settings": {**(LOCAL_SETTINGS if local else DEFAULT_SETTINGS), **json.loads(args.settings)},
            "fallback": "disabled (one model for every role)", "coder_backend": "llm",
            "experiment": "local" if local else "cloud",
            "local_model": local_info, "hardware": hardware() if local else None,
            "driver_timeout_s": args.driver_timeout or (LOCAL_DRIVER_TIMEOUT_S if local else DRIVER_TIMEOUT_S),
            "cap_usd": args.cap_usd, "seed": args.seed, "sample": args.sample,
            "modes": list(MODES) if args.mode == "both" else [args.mode],
            "task_ids": select_tasks(problems, args.sample, args.seed),
            "test_hooks": bool(args.test_hooks),
            "secondary": {"name": "HumanEval+ (EvalPlus v0.1.10, OriginFmt)",
                          "path": str(args.plus_dataset), "sha256": HUMANEVAL_PLUS_SHA256} if plus else None,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    ledger = Ledger(out / "ledger.json", float(manifest["cap_usd"]))
    results_path = out / "results.jsonl"
    rows = [json.loads(x) for x in results_path.read_text().splitlines() if x.strip()] if results_path.exists() else []
    done = {(r["mode"], r["task_id"]): r for r in rows}
    key = _provider_key(manifest["model"]) if not args.test_hooks else ("", None)
    local_run = manifest.get("experiment") == "local"
    if not args.test_hooks and not local_run and not key[1]:
        raise SystemExit(f"{key[0]} is not set")
    driver_timeout = int(manifest.get("driver_timeout_s") or args.driver_timeout or DRIVER_TIMEOUT_S)
    probe_file = out / "probe.json"
    prior_ok = probe_file.exists() and json.loads(probe_file.read_text(encoding="utf-8")).get("ok") is True
    if not args.test_hooks and not local_run and not prior_ok:  # a failed probe is retried on --resume, never trusted
        pr = probe(out, manifest["model"], ledger, key, manifest["settings"])
        if probe_file.exists():  # keep every earlier probe record
            n = len(list(out.glob("probe.failed-*.json"))) + 1
            probe_file.rename(out / f"probe.failed-{n}.json")
        probe_file.write_text(json.dumps(pr, indent=2), encoding="utf-8")
        print("probe:", json.dumps({k: v for k, v in pr.items() if k != "headers"}), flush=True)
        if not pr["ok"]:
            print("probe failed: stopping before any task call", flush=True)
            return 4
    stop = False
    only = set(args.only or ())
    if only - set(manifest["task_ids"]):
        raise SystemExit(f"--only names tasks outside the frozen list: {sorted(only - set(manifest['task_ids']))}")
    for official_id in manifest["task_ids"]:
        if only and official_id not in only:
            continue  # the frozen list is unchanged; the rest runs on a later --resume
        for mode in manifest["modes"]:
            prev = done.get((mode, official_id))
            # Wrong answers and model failures are final; only INFRA_ERROR may be retried.
            if prev and (prev["outcome"] in ("SCORED", "MODEL_FAILURE")
                         or (prev["outcome"] == "INFRA_ERROR" and not args.retry_infra)):
                continue
            attempt = (prev.get("attempt", 0) + 1) if prev else 1
            slug = official_id.replace("/", "-").lower()
            unit = out / "units" / mode / f"{slug}-a{attempt}"
            prepare_unit(unit)
            problem = problems[official_id]
            # Only these three fields ever reach the driver (and so the model).
            (unit / "task.json").write_text(json.dumps({"task_id": official_id, "prompt": problem["prompt"],
                                                        "entry_point": problem["entry_point"]}), encoding="utf-8")
            cmd = [sys.executable, "-I", str(HERE / "bench_driver.py"), "--mode", mode,
                   "--task-file", str(unit / "task.json"), "--task-dir", str(unit), "--code-root", str(CODE_ROOT),
                   "--model", manifest["model"], "--ledger", str(ledger.path), "--cap-usd", str(manifest["cap_usd"]),
                   "--settings", json.dumps(manifest["settings"])]
            if args.test_hooks:
                cmd += ["--test-hooks", args.test_hooks]
            note = None
            t0 = time.time()
            with open(unit / "driver.log", "w", encoding="utf-8") as log:
                try:
                    proc = subprocess.run(cmd, env=task_env(unit, manifest["model"], key), cwd=unit,
                                          stdout=log, stderr=subprocess.STDOUT, timeout=driver_timeout, check=False)
                    if proc.returncode != 0:
                        note = f"driver exit {proc.returncode}"
                except subprocess.TimeoutExpired:
                    note = f"driver timeout after {driver_timeout}s"
            rfile = unit / "result.json"
            result = json.loads(rfile.read_text(encoding="utf-8")) if rfile.exists() else None
            outcome, why = classify(result, note)
            row: dict[str, Any] = {
                "task_id": official_id, "mode": mode, "attempt": attempt, "unit": str(unit.relative_to(out)),
                "outcome": outcome, "outcome_detail": why,
                "hydrameda_verdict": (result or {}).get("hydrameda_verdict"),
                "verdict_reason": (result or {}).get("verdict_reason"),
                "repair_count": (result or {}).get("repair_count", 0),
                "stopped_at": ((result or {}).get("interrupt") or {}).get("action") or (result or {}).get("task_state"),
                "pipeline_status": (result or {}).get("status"),
                "model_failure": (result or {}).get("model_failure"),
                "usage": (result or {}).get("usage"), "elapsed_s": round(time.time() - t0, 2),
                "official_status": None, "official_detail": None, "code_sha256": None,
                "plus_status": None, "plus_detail": None,
            }
            if outcome == "SCORED":
                # Hydrameda's verdict is final (driver exited). Only now run the official tests.
                code = result.get("code") if result else None
                row["code_sha256"] = hashlib.sha256(code.encode()).hexdigest() if code else None
                sc = score_code(code, problem)
                if sc.status == "SANDBOX_ERROR":
                    row["outcome"], row["outcome_detail"] = "INFRA_ERROR", f"official scorer: {sc.detail}"
                else:
                    row["official_status"], row["official_detail"] = sc.status, sc.detail[:300]
                    if plus and official_id in HUMANEVAL_PLUS_INVALID:
                        row["plus_status"], row["plus_detail"] = "PLUS_INVALID", HUMANEVAL_PLUS_INVALID[official_id]
                    elif plus:
                        sp = score_code(code, plus[official_id], plus_limits(), numpy_shim=True)
                        row["plus_status"], row["plus_detail"] = sp.status, sp.detail[:300]
            with open(results_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            rows.append(row)
            print(f"{official_id:16s} {mode:9s} {row['outcome']:11s} verdict={row['hydrameda_verdict']} "
                  f"official={row['official_status']} plus={row['plus_status']} cost=${(row['usage'] or {}).get('cost_usd', 0):.4f}", flush=True)
            if row["outcome"] in ("BUDGET_STOP", "CONFIG_STOP"):
                stop = True
                break
        if stop:
            break
    summary = summarize(rows, manifest, ledger.snapshot())
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary["modes"], indent=1))
    return 3 if stop else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--retry-infra", action="store_true")
    ap.add_argument("--model", default="cerebras/gpt-oss-120b")
    ap.add_argument("--cap-usd", type=float, default=None)
    ap.add_argument("--settings", default="{}")
    ap.add_argument("--mode", choices=(*MODES, "both"), default="both")
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--seed", type=int, default=20261226)
    ap.add_argument("--dataset", type=Path, default=DATASET)
    ap.add_argument("--dataset-sha256", default=HUMANEVAL_SHA256)
    ap.add_argument("--plus-dataset", type=lambda v: Path(v) if v else None, default=PLUS_DATASET,
                    help="secondary HumanEval+ scorer; pass '' to disable")
    ap.add_argument("--driver-timeout", type=int, default=None,
                    help=f"default {DRIVER_TIMEOUT_S}s cloud, {LOCAL_DRIVER_TIMEOUT_S}s local")
    ap.add_argument("--only", action="append", metavar="TASK_ID",
                    help="run only these tasks of the frozen list now (repeatable); resume runs the rest")
    ap.add_argument("--allow-dirty", action="store_true", help="tests only")
    ap.add_argument("--allow-in-repo", action="store_true", help="tests only")
    ap.add_argument("--test-hooks", default=None, help="tests only: fake model/verifier module")
    args = ap.parse_args(argv)
    if not args.resume and args.cap_usd is None:
        ap.error("--cap-usd is required")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
