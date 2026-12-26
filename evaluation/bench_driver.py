"""One benchmark task in one fresh process (harness only; started by evaluation/bench_run.py).

Isolation contract (checked here, set up by the orchestrator):
* HYDRAMEDA_ROOT, OBSIDIAN_VAULT_PATH, HYDRAMEDA_STATE_DB and HYDRAMEDA_EXPERIENCE_STORE all point
  inside this task's own new directory, so LanceDB, worktrees, vault notes, lessons and
  checkpoints start empty and are never shared with another task.
* The target repository is a new empty git repo inside the task directory.
* The task file given to this process holds only the official `prompt` and `entry_point`.
  Official tests and canonical solutions never reach this process; official scoring runs in
  the orchestrator after this process has exited.
* Every role is pinned to one model with no fallback chain; every model call goes through
  `MeteredCompletion` (spending cap, full prompt/response/usage records).

Hydrameda mode runs the real graph with the existing `eval_harness` trusted policy for the
specification gate and `require_consolidation_approval=True`, so a verified change stops at the
human consolidation interrupt. The verdict is read there; the interrupt is never resumed.

Baseline mode makes one direct call to the same model with the same settings, no pipeline.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

ROLE_ENV = ("ARCHITECT", "PLANNER", "CODER", "REPAIRER", "REVIEWER",
            "REPOSITORY_ANALYZER", "VERIFICATION_ANALYZER")


def hydrameda_prompt(task: dict[str, Any]) -> str:
    """Task text for the pipeline: the official prompt only, no tests, no solution."""
    return (f"Implement the Python function `{task['entry_point']}` in `module.py` exactly as "
            f"specified by its signature and docstring below. Write your own pytest tests in "
            f"`test_module.py`.\n\n{task['prompt']}")


def baseline_prompt(task: dict[str, Any]) -> str:
    return (f"Complete the Python function `{task['entry_point']}` below so that it satisfies its "
            f"docstring. Reply with the complete Python module (imports, the function, and any "
            f"helpers) in a single ```python code block and nothing else.\n\n{task['prompt']}")


_BLOCK = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)```", re.DOTALL)


def extract_code(text: str | None) -> str | None:
    if not text:
        return None
    blocks = _BLOCK.findall(text)
    return (max(blocks, key=len) if blocks else text).strip() + "\n"


def _check_isolation(task_dir: Path) -> None:
    for var in ("HYDRAMEDA_ROOT", "OBSIDIAN_VAULT_PATH", "HYDRAMEDA_STATE_DB", "HYDRAMEDA_EXPERIENCE_STORE"):
        val = os.environ.get(var, "")
        if not val or not Path(val).resolve().is_relative_to(task_dir):
            raise SystemExit(f"isolation check failed: {var} must be inside {task_dir}")
    if os.environ.get("HYDRAMEDA_TRUSTED_POLICY"):
        raise SystemExit("isolation check failed: HYDRAMEDA_TRUSTED_POLICY must not be set globally")
    if os.environ.get("HYDRAMEDA_CODER_BACKEND", "llm") != "llm":
        raise SystemExit("benchmark uses the default coder backend (llm)")


# Exceptions caused by what the model returned (empty, unparsable or schema-invalid output), as
# opposed to the provider or the harness failing. Matched by class name along the cause chain so
# the driver does not import product internals just to classify.
MODEL_OUTPUT_ERRORS = ("MalformedResponseError", "StructuredOutputValidationError", "JSONDecodeError",
                       "ValidationError")


def model_failure(exc: BaseException) -> str | None:
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if type(e).__name__ in MODEL_OUTPUT_ERRORS:
            return f"{type(e).__name__}: {str(e)[:300]}"
        e = e.__cause__ or e.__context__
    return None


def _load_hooks(path: str | None) -> Any:
    if not path:
        return None
    spec = importlib.util.spec_from_file_location("bench_test_hooks", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pick_module(files: dict[str, str], entry_point: str) -> tuple[str | None, str | None]:
    if "module.py" in files:
        return "module.py", files["module.py"]
    pat = re.compile(rf"^\s*def\s+{re.escape(entry_point)}\s*\(", re.MULTILINE)
    for name, src in sorted(files.items()):
        if name.endswith(".py") and not name.startswith("test_") and pat.search(src):
            return name, src
    return None, None


def run_hydrameda(task: dict[str, Any], task_dir: Path, task_id: str) -> dict[str, Any]:
    from langgraph_engine import graph

    repo = task_dir / "repo"
    repo.mkdir()
    app = graph.build_hydrameda_graph(db_path=Path(os.environ["HYDRAMEDA_STATE_DB"]))
    cfg = {"configurable": {"thread_id": task_id}}
    initial = {
        "task_id": task_id, "task_state": graph.TaskState.CREATED.value,
        "user_prompt": hydrameda_prompt(task), "repo_path": str(repo),
        # Existing product policy for evaluation harnesses: approves the *specification* gate only.
        "auto_approve": True, "trusted_policy": "eval_harness",
        # ...while the consolidation/merge gate still requires a human. We stop there.
        "require_consolidation_approval": True, "destructive_approved": False, "merge_approved": False,
        "approval_status": "PENDING", "route": "execute", "current_files": {}, "target_files": [],
        "repair_count": 0, "retry_count": 0, "structured_logs": [], "status": "PENDING", "error": "",
    }
    app.invoke(initial, cfg)
    snap = app.get_state(cfg)
    values = dict(snap.values or {})
    interrupt = None
    for t in snap.tasks or ():
        if t.interrupts:
            interrupt = t.interrupts[0].value
            break

    verification = values.get("verification_report") or {}
    diag = verification.get("failure_diagnostics") or {}
    infra_verifier = (diag.get("category") == "INFRASTRUCTURE_ERROR"
                      or any("infrastructure error" in str(e.get("message", "")).lower()
                             for e in values.get("structured_logs") or []))
    if isinstance(interrupt, dict) and interrupt.get("action") == "review_and_consolidate" \
            and interrupt.get("verification_passed") is True:
        verdict, reason = "ACCEPT", "verified; stopped at human consolidation gate (not approved)"
    elif isinstance(interrupt, dict):
        verdict, reason = "REJECT", f"stopped at {interrupt.get('action')}"
    else:
        verdict = "REJECT"
        reason = (values.get("error") or values.get("consolidation_skip_reason")
                  or (values.get("error_analysis") or {}).get("summary") or values.get("status") or "not verified")
    files = dict(values.get("current_files") or {})
    module_name, module_src = _pick_module(files, task["entry_point"])
    return {
        "hydrameda_verdict": verdict, "verdict_reason": str(reason)[:500],
        "infra_verifier": infra_verifier,
        "interrupt": {k: interrupt.get(k) for k in ("action", "manifest_hash", "verification_passed")}
        if isinstance(interrupt, dict) else None,
        "status": values.get("status"), "task_state": values.get("task_state"),
        "technical_verification_status": values.get("technical_verification_status"),
        "semantic_compliance_status": values.get("semantic_compliance_status"),
        "specification_fidelity_status": values.get("specification_fidelity_status"),
        "repair_count": int(values.get("repair_count") or 0),
        "files": files, "module_file": module_name, "code": module_src,
        "spec_md": values.get("spec_md", ""),
    }


def run_baseline(task: dict[str, Any], model: str, max_tokens: int) -> dict[str, Any]:
    import litellm
    resp = litellm.completion(model=model, messages=[{"role": "user", "content": baseline_prompt(task)}],
                              max_tokens=max_tokens)
    content = resp.choices[0].message.content
    code = extract_code(content)
    return {"hydrameda_verdict": None, "verdict_reason": "baseline (no pipeline)", "repair_count": 0,
            "code": code, "module_file": "module.py" if content else None,
            "infra_verifier": False,
            # Scored as written (an empty answer fails the official tests); flagged, not INFRA.
            "model_failure": None if code and code.strip() else "empty or missing code in the reply"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("hydrameda", "baseline"), required=True)
    ap.add_argument("--task-file", required=True)
    ap.add_argument("--task-dir", required=True)
    ap.add_argument("--code-root", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--cap-usd", type=float, required=True)
    ap.add_argument("--settings", default="{}")
    ap.add_argument("--baseline-max-tokens", type=int, default=8192)
    ap.add_argument("--test-hooks", default=None, help="tests only: fake completion/verifier module")
    args = ap.parse_args(argv)

    task_dir = Path(args.task_dir).resolve()
    _check_isolation(task_dir)
    code_root = Path(args.code_root).resolve()
    sys.path.insert(0, str(code_root / "langgraph_engine"))  # graph.py imports `preprocessor` top-level
    sys.path.insert(0, str(code_root))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from evaluation.bench_meter import PRICES, Ledger, MeteredCompletion
    task = json.loads(Path(args.task_file).read_text(encoding="utf-8"))
    if set(task) - {"task_id", "prompt", "entry_point"}:
        raise SystemExit(f"task file carries forbidden fields: {sorted(set(task) - {'task_id', 'prompt', 'entry_point'})}")

    hooks = _load_hooks(args.test_hooks)
    import litellm
    transport = hooks.completion if hooks else litellm.completion
    price = PRICES.get(args.model)
    if price is None:
        if not hooks:
            raise SystemExit(f"no verified price for {args.model!r}; refusing to run")
        price = hooks.PRICE
    meter = MeteredCompletion(transport, price, Ledger(Path(args.ledger), args.cap_usd),
                              json.loads(args.settings), task_dir / "calls.jsonl")
    litellm.completion = meter  # the router calls litellm.completion at call time
    if args.mode == "hydrameda" and hooks and getattr(hooks, "verifier", None):
        from langgraph_engine import graph
        graph.set_verifier_handler(hooks.verifier)

    t0 = time.time()
    run_id = task_dir.name
    result: dict[str, Any]
    try:
        if args.mode == "hydrameda":
            result = run_hydrameda(task, task_dir, run_id)
        else:
            result = run_baseline(task, args.model, args.baseline_max_tokens)
        result["driver_error"] = None
    except Exception as e:  # noqa: BLE001 - any crash is recorded, never counted as a verdict
        result = {"hydrameda_verdict": None, "code": None, "repair_count": 0, "infra_verifier": False,
                  "driver_error": f"{type(e).__name__}: {e}", "model_failure": model_failure(e),
                  "traceback": traceback.format_exc()[-4000:]}
    result["elapsed_s"] = round(time.time() - t0, 2)
    result["usage"] = meter.totals()
    (task_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
