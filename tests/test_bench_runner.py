"""Benchmark runner (evaluation/bench_run.py + bench_driver.py + bench_meter.py) with a fake model.

No network and no spend: the driver's model transport is tests/fakes/fake_bench_model.py. The
Hydrameda graph itself is the real product graph; only the deterministic Docker verifier is faked
(as in the other graph tests). Official scoring is the real Docker scorer.
"""
from __future__ import annotations

import gzip
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from evaluation import bench_driver, bench_run
from evaluation.bench_meter import (
    LOCAL_MAX_CONTEXT,
    PRICES,
    BudgetExceeded,
    Ledger,
    MeteredCompletion,
    PinViolation,
    Price,
    classify_error,
    is_local_endpoint,
    worst_case_input_tokens,
)
from evaluation.humaneval_official import HUMANEVAL_PLUS_SHA256, load_problems
from tests.test_humaneval_scorer import needs_sandbox

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fakes" / "fake_bench_model.py"


def _load() -> dict[str, Any]:
    if not bench_run.DATASET.exists():
        return {}
    with gzip.open(bench_run.DATASET, "rt", encoding="utf-8") as fh:
        return {json.loads(x)["task_id"]: json.loads(x) for x in fh}


PROBLEMS = _load()
PLUS = load_problems(bench_run.PLUS_DATASET, HUMANEVAL_PLUS_SHA256) if bench_run.PLUS_DATASET.exists() else {}
SEED, SAMPLE = 1, 2  # -> HumanEval/34 and HumanEval/145 (recorded in the manifest)


def _hooks(tmp: Path, cfg: dict[str, Any]) -> Path:
    hooks = tmp / "hooks.py"
    shutil.copy2(FAKE, hooks)
    cfg.setdefault("log", str(tmp / "model_calls.jsonl"))
    hooks.with_suffix(".json").write_text(json.dumps(cfg))
    return hooks


def _run(tmp: Path, hooks: Path, *extra: str, cap: str = "1") -> int:
    args = ["--out", str(tmp / "run"), "--model", "fake/model", "--sample", str(SAMPLE), "--seed", str(SEED),
            "--test-hooks", str(hooks), "--allow-dirty", *extra]
    if "--resume" not in extra:
        args += ["--cap-usd", cap]
    return bench_run.main(args)


def _rows(tmp: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (tmp / "run" / "results.jsonl").read_text().splitlines()]


def _calls(tmp: Path) -> list[dict[str, Any]]:
    p = tmp / "model_calls.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def _canonical(tid: str, marker: str = "") -> str:
    p = PROBLEMS[tid]
    return p["prompt"] + p["canonical_solution"] + (f"\n# {marker}\n" if marker else "")


# --------------------------------------------------------------------------- end to end
@needs_sandbox
def test_end_to_end_structured_verdicts_and_no_leakage(tmp_path: Path) -> None:
    ids = bench_run.select_tasks(PROBLEMS, SAMPLE, SEED)
    assert ids == ["HumanEval/34", "HumanEval/145"]
    good, bad = ids
    # First task gets correct code (with a unique marker); second gets wrong code.
    hooks = _hooks(tmp_path, {"code": {PROBLEMS[good]["entry_point"]: _canonical(good, "MARKER-TASK-ONE-OUTPUT")}})
    assert _run(tmp_path, hooks) == 0

    manifest = json.loads((tmp_path / "run" / "manifest.json").read_text())
    assert manifest["task_ids"] == ids and manifest["seed"] == SEED
    assert manifest["fallback"].startswith("disabled") and manifest["coder_backend"] == "llm"

    rows = {(r["task_id"], r["mode"]): r for r in _rows(tmp_path)}
    assert rows[(good, "hydrameda")]["hydrameda_verdict"] == "ACCEPT"
    assert rows[(good, "hydrameda")]["official_status"] == "PASS"
    # Fake verifier accepts the wrong code: the official tests must catch it (a false accept).
    assert rows[(bad, "hydrameda")]["hydrameda_verdict"] == "ACCEPT"
    assert rows[(bad, "hydrameda")]["official_status"] == "FAIL"
    assert rows[(good, "baseline")]["official_status"] == "PASS"
    assert rows[(bad, "baseline")]["official_status"] == "FAIL"
    # Secondary HumanEval+ score is recorded next to the primary one.
    assert rows[(good, "hydrameda")]["plus_status"] == "PASS"
    assert rows[(bad, "hydrameda")]["plus_status"] == "FAIL"
    assert manifest["secondary"]["sha256"] == HUMANEVAL_PLUS_SHA256
    for r in rows.values():
        assert r["outcome"] == "SCORED" and r["usage"]["calls"] >= 1 and r["usage"]["cost_usd"] > 0

    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    hyd = summary["modes"]["hydrameda"]
    assert hyd["confusion"] == {"accept_pass": 1, "accept_fail": 1, "reject_pass": 0, "reject_fail": 0}
    assert hyd["false_accept_rate"] == 1.0 and hyd["false_reject_rate"] == 0.0
    assert hyd["plus_confusion"] == {"accept_pass": 1, "accept_fail": 1, "reject_pass": 0, "reject_fail": 0}
    assert summary["paired"] == {"tasks_scored_in_both": 2, "hydrameda_only_pass": 0,
                                 "baseline_only_pass": 0, "mcnemar_exact_p": None}

    # ---- leakage: what the model saw
    calls = _calls(tmp_path)
    assert calls, "fake model was never called"
    for tid in ids:
        p = PROBLEMS[tid]
        test_lines = [ln.strip() for ln in p["test"].splitlines() if ln.strip().startswith("assert")]
        body = p["canonical_solution"].strip()
        for c in calls:
            text = json.dumps(c["messages"])
            seen = "\n".join(m["content"] for m in c["messages"])
            assert "def check(candidate)" not in seen and "METADATA" not in seen
            assert not any(t in seen for t in test_lines), f"official test line leaked for {tid}"
            assert body not in seen, f"canonical solution leaked for {tid}"
            assert "official_status" not in text and "HE-RESULT" not in text
            assert "plus_status" not in text
        # HumanEval+ (secondary scorer): no test helper, input list, expected output or solution.
        pp = PLUS[tid]
        plus_markers = ["def assertion(", "is_floats", "np.allclose", "inputs = [", "results = ["]
        inputs_line = next(ln for ln in pp["test"].splitlines() if ln.strip().startswith("inputs = "))
        results_line = next(ln for ln in pp["test"].splitlines() if ln.strip().startswith("results = "))
        # 40-char windows from the HumanEval+ input and expected-output lists (the first window of
        # each starts with the list itself, so it cannot coincide with docstring examples).
        windows = [inputs_line.strip()[:40], results_line.strip()[:40],
                   inputs_line[len(inputs_line) // 2:len(inputs_line) // 2 + 40]]
        for c in calls:
            seen = "\n".join(m["content"] for m in c["messages"])
            assert not any(mk in seen for mk in plus_markers), f"HumanEval+ test text leaked for {tid}"
            assert not any(w in seen for w in windows), f"HumanEval+ inputs/outputs leaked for {tid}"
            assert pp["canonical_solution"].strip() not in seen, f"HumanEval+ solution leaked for {tid}"
    second = [c for c in calls if PROBLEMS[bad]["entry_point"] in json.dumps(c["messages"])]
    assert second and not any("MARKER-TASK-ONE-OUTPUT" in json.dumps(c["messages"]) for c in second), \
        "an earlier task's output reached a later task's prompt"
    # Every call used the one pinned model and the pinned temperature.
    assert {c["model"] for c in calls} == {"fake/model"}
    assert {c["temperature"] for c in calls} == {bench_run.DEFAULT_SETTINGS["temperature"]}

    # ---- isolation: each unit has its own empty world; official tests never written there
    units = sorted((tmp_path / "run" / "units").glob("*/*"))
    assert len(units) == 4
    for u in units:
        assert set(json.loads((u / "task.json").read_text())) == {"task_id", "prompt", "entry_point"}
        for f in u.rglob("*"):
            if f.is_file() and not f.is_symlink() and f.stat().st_size < 2_000_000:
                assert b"def check(candidate)" not in f.read_bytes(), f"official test written into {f}"
    dbs = {str((u / "hroot" / "state.db").resolve()) for u in units if (u / "hroot" / "state.db").exists()}
    assert len(dbs) == 2  # one checkpoint DB per Hydrameda unit, none shared

    # ---- the human consolidation gate was reached and NOT approved: nothing committed
    for tid in ids:
        u = tmp_path / "run" / rows[(tid, "hydrameda")]["unit"]
        res = json.loads((u / "result.json").read_text())
        assert res["interrupt"]["action"] == "review_and_consolidate"
        log = subprocess.run(["git", "-C", str(u / "repo"), "log", "--all", "--format=%s"],
                             capture_output=True, text=True, check=True).stdout.split("\n")
        assert [x for x in log if x] == ["Initial root commit"]

    # ---- resume is a no-op once everything is scored (no new model calls)
    n = len(calls)
    assert _run(tmp_path, hooks, "--resume") == 0
    assert len(_calls(tmp_path)) == n and len(_rows(tmp_path)) == 4


@needs_sandbox
def test_provider_error_is_infra_error_then_retry(tmp_path: Path) -> None:
    good = "HumanEval/34"
    entry = PROBLEMS[good]["entry_point"]
    hooks = _hooks(tmp_path, {"code": {entry: _canonical(good)}, "fail": {entry: "RateLimitError"}})
    assert _run(tmp_path, hooks, "--mode", "baseline") == 0
    rows = {r["task_id"]: r for r in _rows(tmp_path)}
    assert rows[good]["outcome"] == "INFRA_ERROR" and rows[good]["official_status"] is None
    assert "rate_limit" in rows[good]["outcome_detail"]
    s = json.loads((tmp_path / "run" / "summary.json").read_text())["modes"]["baseline"]
    assert s["infra_error"] == 1 and s["scored"] == 1  # the other task scored normally

    # Plain resume does not retry; --retry-infra does, as a new attempt in a new directory.
    assert _run(tmp_path, hooks, "--resume") == 0
    assert len(_rows(tmp_path)) == 2
    cfg = json.loads(hooks.with_suffix(".json").read_text())
    cfg["fail"] = {}
    hooks.with_suffix(".json").write_text(json.dumps(cfg))
    assert _run(tmp_path, hooks, "--resume", "--retry-infra") == 0
    last = _rows(tmp_path)[-1]
    assert (last["task_id"], last["attempt"], last["outcome"], last["official_status"]) == (good, 2, "SCORED", "PASS")
    assert (tmp_path / "run" / "units" / "baseline" / "humaneval-34-a1").is_dir()  # attempt 1 kept


def test_budget_cap_stops_before_sending(tmp_path: Path) -> None:
    hooks = _hooks(tmp_path, {})
    # Fake price is $1/M in, $2/M out; a baseline call reserves > $0.016 (8192 max tokens).
    assert _run(tmp_path, hooks, "--mode", "baseline", cap="0.01") == 3
    rows = _rows(tmp_path)
    assert len(rows) == 1 and rows[0]["outcome"] == "BUDGET_STOP"
    assert _calls(tmp_path) == []  # the call was refused, never sent
    ledger = json.loads((tmp_path / "run" / "ledger.json").read_text())
    assert ledger["spent_usd"] == 0.0 and ledger["refused"] == 1


def test_run_dir_inside_repo_and_unpriced_model_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="outside the Hydrameda repository"):
        bench_run.main(["--out", str(ROOT / "benchmarks" / "_nope"), "--cap-usd", "1"])
    with pytest.raises(SystemExit, match="no verified price"):
        bench_run.main(["--out", str(tmp_path / "r"), "--cap-usd", "1", "--model", "openai/gpt-4o", "--allow-dirty"])
    with pytest.raises(SystemExit):
        bench_run.main(["--out", str(tmp_path / "r2")])  # cap is mandatory


# --------------------------------------------------------------------------- driver
def test_driver_refuses_leaky_task_file_and_shared_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unit = tmp_path / "u"
    bench_run.prepare_unit(unit)
    for k, v in bench_run.task_env(unit, "fake/model", ("", None)).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("HYDRAMEDA_TRUSTED_POLICY", raising=False)
    (unit / "task.json").write_text(json.dumps({"task_id": "x", "prompt": "p", "entry_point": "f", "test": "leak"}))
    base = ["--mode", "baseline", "--task-file", str(unit / "task.json"), "--task-dir", str(unit),
            "--code-root", str(ROOT), "--model", "fake/model", "--ledger", str(tmp_path / "l.json"), "--cap-usd", "1"]
    with pytest.raises(SystemExit, match="forbidden fields"):
        bench_driver.main(base)
    monkeypatch.setenv("HYDRAMEDA_STATE_DB", str(ROOT / "state.db"))
    with pytest.raises(SystemExit, match="isolation check failed: HYDRAMEDA_STATE_DB"):
        bench_driver.main(base)


def test_task_env_is_an_allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "should-not-pass")
    monkeypatch.setenv("HYDRAMEDA_TRUSTED_POLICY", "eval_harness")
    env = bench_run.task_env(tmp_path, "cerebras/gpt-oss-120b", ("CEREBRAS_API_KEY", "k"))
    assert "GROQ_API_KEY" not in env and "HYDRAMEDA_TRUSTED_POLICY" not in env
    assert env["CEREBRAS_API_KEY"] == "k"
    roles = {k: v for k, v in env.items() if k.endswith("_MODEL")}
    assert roles and set(roles.values()) == {"cerebras/gpt-oss-120b"}  # single model, no chain


def test_prompts_carry_only_the_official_prompt() -> None:
    task = {"task_id": "HumanEval/0", "prompt": "def f():\n    '''doc'''\n", "entry_point": "f"}
    for build in (bench_driver.hydrameda_prompt, bench_driver.baseline_prompt):
        text = build(task)
        assert task["prompt"] in text and "check(" not in text and "assert" not in text


def test_mcnemar_and_wilson() -> None:
    assert bench_run.mcnemar_exact(0, 0) is None
    assert bench_run.mcnemar_exact(5, 0) == 0.0625  # 2 * 0.5**5
    assert bench_run.mcnemar_exact(3, 3) == 1.0
    interval = bench_run.wilson(5, 10)
    assert interval is not None
    lo, hi = interval
    assert lo < 0.5 < hi and bench_run.wilson(0, 0) is None


def test_extract_code() -> None:
    assert bench_driver.extract_code("x\n```python\ndef f():\n    return 1\n```\n") == "def f():\n    return 1\n"
    assert bench_driver.extract_code(None) is None


# --------------------------------------------------------------------------- meter
P = Price("m/x", 1.0, 2.0, 1000, "u", "d")


def _resp(p: int | None = 10, c: int | None = 5) -> Any:
    from types import SimpleNamespace as N
    usage = N(prompt_tokens=p, completion_tokens=c) if p is not None else None
    return N(choices=[N(message=N(content="ok"))], usage=usage)


def _meter(tmp: Path, transport: Any, cap: float = 1.0) -> MeteredCompletion:
    return MeteredCompletion(transport, P, Ledger(tmp / "l.json", cap), {"temperature": 0.1}, tmp / "c.jsonl")


def test_meter_charges_actual_usage_and_records_prompts(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    def complete(**kw: Any) -> Any:
        seen.append(kw)
        return _resp()

    m = _meter(tmp_path, complete)
    m(model="m/x", messages=[{"role": "user", "content": "hi"}], max_tokens=100, temperature=0.9,
      fallbacks=["other/model"])
    assert seen[0]["temperature"] == 0.1 and "fallbacks" not in seen[0] and seen[0]["num_retries"] == 0
    rec = json.loads((tmp_path / "c.jsonl").read_text())
    assert rec["messages"][0]["content"] == "hi" and rec["cost_basis"] == "usage"
    assert rec["cost_usd"] == pytest.approx((10 * 1 + 5 * 2) / 1e6)
    led = json.loads((tmp_path / "l.json").read_text())
    assert led["reserved_usd"] == 0.0 and led["spent_usd"] == pytest.approx(2e-5)


def test_meter_refuses_other_model_and_unbounded_calls(tmp_path: Path) -> None:
    m = _meter(tmp_path, lambda **kw: _resp())
    with pytest.raises(BudgetExceeded, match="not the pinned model"):
        m(model="m/other", messages=[], max_tokens=10)
    with pytest.raises(BudgetExceeded, match="unbounded"):
        m(model="m/x", messages=[])


def test_meter_worst_case_when_usage_missing_or_maybe_billed(tmp_path: Path) -> None:
    m = _meter(tmp_path, lambda **kw: _resp(None))
    m(model="m/x", messages=[{"content": "abc"}], max_tokens=50)
    assert m.records[-1].cost_basis == "worst_case"

    class Timeout(Exception):
        pass

    class RateLimitError(Exception):
        pass

    def timeout(**kw: Any) -> Any:
        raise Timeout("request timed out")

    def ratelimit(**kw: Any) -> Any:
        raise RateLimitError("429")

    for fn, kind, billed in ((timeout, "timeout", True), (ratelimit, "rate_limit", False)):
        mm = _meter(tmp_path / kind, fn)
        with pytest.raises((Timeout, RateLimitError)):
            mm(model="m/x", messages=[{"content": "abc"}], max_tokens=50)
        r = mm.records[-1]
        assert r.error_kind == kind and (r.cost_usd > 0) is billed


def test_meter_cap_counts_inflight_reservations(tmp_path: Path) -> None:
    led = Ledger(tmp_path / "l.json", 0.001)
    led.reserve(0.0006)
    with pytest.raises(BudgetExceeded):
        led.reserve(0.0006)
    led.settle(0.0006, 0.0001)
    led.reserve(0.0006)
    with pytest.raises(ValueError, match="cap differs"):
        Ledger(tmp_path / "l.json", 5.0).reserve(0.0)


def test_worst_case_input_overestimates() -> None:
    msgs = [{"content": "word " * 1000}]
    assert worst_case_input_tokens(msgs) >= 5000  # ~1000-1300 real tokens


def test_error_classification() -> None:
    assert classify_error(type("RateLimitError", (Exception,), {})("x")) == "rate_limit"
    assert classify_error(type("APIConnectionError", (Exception,), {})("x")) == "connection"
    assert classify_error(type("AuthenticationError", (Exception,), {})("x")) == "auth"
    assert classify_error(BudgetExceeded("x")) == "budget"
    # Observed live from Cerebras on 2026-12-26 (account without credit): refused, not billed.
    assert classify_error(type("APIError", (Exception,), {})(
        "CerebrasException - Payment required to access this resource. Visit your billing tab.")) == "billing"


def test_prices_are_from_official_model_pages() -> None:
    cloud = {m: p for m, p in PRICES.items() if not p.local}
    assert set(cloud) == {"cerebras/gpt-oss-120b", "groq/openai/gpt-oss-120b"}
    for model, p in cloud.items():
        assert p.model == model and p.input_per_m > 0 and p.output_per_m > 0 and p.api_base is None
        assert p.source_url.startswith(("https://inference-docs.cerebras.ai/", "https://console.groq.com/docs/"))
    # Local entries are $0 and may only name the loopback Ollama endpoint and the 32K context.
    for model, p in PRICES.items():
        if p.local:
            assert model.startswith("ollama_chat/") and p.input_per_m == p.output_per_m == 0.0
            assert is_local_endpoint(p.api_base) and p.max_context == LOCAL_MAX_CONTEXT == 32_768


# --------------------------------------------------------------------------- pre-run probe
def _fake_litellm(monkeypatch: pytest.MonkeyPatch, headers: dict[str, str] | None, exc: Exception | None = None) -> None:
    from types import SimpleNamespace as N

    import litellm

    def completion(**kw: Any) -> Any:
        if exc:
            raise exc
        r = N(choices=[N(message=N(content="ok"))], usage=N(prompt_tokens=12, completion_tokens=1))
        r._hidden_params = {"additional_headers": headers or {}}
        return r
    monkeypatch.setattr(litellm, "completion", completion)


@pytest.mark.parametrize("headers, exc, ok, kind", [
    ({"x-ratelimit-limit-tokens-minute": "500000"}, None, True, None),
    ({"x-ratelimit-limit-tokens-minute": "8000"}, None, False, None),          # cannot fit 10K
    ({}, None, False, None),                                                    # unconfirmable
    (None, type("APIError", (Exception,), {})("402 Payment required"), False, "billing"),
])
def test_probe_gates_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headers, exc, ok, kind) -> None:
    _fake_litellm(monkeypatch, headers, exc)
    led = Ledger(tmp_path / "ledger.json", 0.99)
    res = bench_run.probe(tmp_path, "cerebras/gpt-oss-120b", led, ("CEREBRAS_API_KEY", "k"), {"temperature": 0.1})
    assert res["ok"] is ok and res.get("error_kind") == kind
    snap = led.snapshot()
    assert snap["calls"] == 1 and snap["spent_usd"] <= 0.0001  # counted in the same cap


def test_failed_probe_is_retried_on_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_probe(out: Path, *a: Any) -> dict[str, Any]:
        calls.append("probe")
        return {"ok": len(calls) > 1, "error_kind": None if len(calls) > 1 else "billing"}
    monkeypatch.setattr(bench_run, "probe", fake_probe)
    monkeypatch.setenv("CEREBRAS_API_KEY", "x")
    base = ["--out", str(tmp_path / "run"), "--model", "cerebras/gpt-oss-120b", "--sample", "1", "--allow-dirty",
            "--mode", "baseline", "--plus-dataset", ""]
    assert bench_run.main([*base, "--cap-usd", "0.01"]) == 4
    def no_task(unit: Path) -> None:  # stop before any task (and any real model call)
        raise RuntimeError("task loop reached")
    monkeypatch.setattr(bench_run, "prepare_unit", no_task)
    with pytest.raises(RuntimeError, match="task loop reached"):
        bench_run.main([*base, "--resume"])  # probe runs again because the first failed
    assert calls == ["probe", "probe"]
    assert (tmp_path / "run" / "probe.failed-1.json").exists()
    assert json.loads((tmp_path / "run" / "probe.json").read_text())["ok"] is True


# --------------------------------------------------------------------------- local Ollama mode
LOCAL = "ollama_chat/qwen2.5-coder-3b-32k"


def _local_meter(tmp: Path, transport: Any, **settings: Any) -> MeteredCompletion:
    return MeteredCompletion(transport, PRICES[LOCAL], Ledger(tmp / "l.json", 0.01),
                             {"temperature": 0.1, "seed": 7, **settings}, tmp / "c.jsonl")


def test_local_meter_only_reaches_loopback_ollama(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []

    def transport(**kw: Any) -> Any:
        sent.append(kw)
        return _resp(10, 5)

    m = _local_meter(tmp_path, transport)
    m(model=LOCAL, messages=[{"role": "user", "content": "hi"}], max_tokens=8,
      api_key="csk-should-be-dropped", api_base="http://localhost:11434")
    assert sent[0]["api_base"] == "http://127.0.0.1:11434" and "api_key" not in sent[0]
    assert sent[0]["seed"] == 7 and sent[0]["num_retries"] == 0 and sent[0].get("timeout") is None
    assert m.records[0].cost_usd == 0.0
    # Another model (a cloud fallback) or another endpoint is refused and never sent.
    for kw in ({"model": "cerebras/gpt-oss-120b"}, {"model": "ollama_chat/qwen2.5-coder-3b-64k"},
               {"model": LOCAL, "api_base": "https://api.cerebras.ai/v1"},
               {"model": LOCAL, "api_base": "http://10.0.0.5:11434"},
               {"model": LOCAL, "base_url": "http://127.0.0.1:4000/v1"}):
        with pytest.raises(PinViolation):
            m(messages=[{"role": "user", "content": "hi"}], max_tokens=8, **kw)
    assert len(sent) == 1
    with pytest.raises(PinViolation):  # a local price pointing anywhere else cannot even be built
        MeteredCompletion(transport, Price(LOCAL, 0, 0, 32_768, "x", "x", local=True,
                                           api_base="https://ollama.example.com"),
                          Ledger(tmp_path / "l2.json", 0.01), {}, tmp_path / "c2.jsonl")
    assert classify_error(PinViolation("x")) == "pin_violation"
    assert bench_run.classify({"usage": {"errors": ["pin_violation"]}}, None)[0] == "CONFIG_STOP"


def test_local_meter_flags_truncation(tmp_path: Path) -> None:
    def cut(**kw: Any) -> Any:
        r = _resp(30_000, 8)
        r.choices[0].finish_reason = "length"
        return r

    m = _local_meter(tmp_path, cut)
    m(model=LOCAL, messages=[{"role": "user", "content": "x"}], max_tokens=8)
    rec = m.records[0]
    assert rec.output_truncated and rec.finish_reason == "length"
    assert not rec.prompt_truncation_suspect  # 30_000 + 8 fits in 32_768
    m(model=LOCAL, messages=[{"role": "user", "content": "x" * 200_000}], max_tokens=4096)
    assert m.records[1].prompt_truncation_suspect  # >= 33K tokens even at 6 bytes/token
    t = m.totals()
    assert t["output_truncated_calls"] == 2 and t["prompt_truncation_suspect_calls"] == 1


def test_local_task_env_never_carries_a_provider_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for k in ("CEREBRAS_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "LITELLM_MASTER_KEY"):
        monkeypatch.setenv(k, "should-not-pass")
    key = bench_run._provider_key(LOCAL)
    assert key == ("", None)
    env = bench_run.task_env(tmp_path, LOCAL, ("CEREBRAS_API_KEY", "leak"))  # even if one is handed in
    assert not [k for k in env if k.endswith("_KEY")]
    roles = {k: v for k, v in env.items() if k.endswith("_MODEL")}
    assert len(roles) == 7 and set(roles.values()) == {LOCAL}


def test_local_router_chain_has_no_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hydra_router.registry import ModelRegistry, ModelRole
    for k, v in bench_run.task_env(tmp_path, LOCAL, ("", None)).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CEREBRAS_API_KEY", "present-but-unused")
    reg = ModelRegistry(root_dir=tmp_path)
    for role in ModelRole:
        chain = reg.get_active_models(role)
        assert [s.model for s in chain] == [LOCAL], role


def test_model_failure_is_separate_and_not_retried() -> None:
    from hydra_router.exceptions import MalformedResponseError
    try:
        try:
            raise MalformedResponseError(model=LOCAL, provider="ollama_chat", message="empty")
        except MalformedResponseError as inner:
            raise RuntimeError("node crashed") from inner
    except RuntimeError as e:
        failure = bench_driver.model_failure(e)
        assert failure and "MalformedResponseError" in failure
    assert bench_driver.model_failure(RuntimeError("docker died")) is None
    res: dict[str, Any] = {"usage": {"errors": []}, "driver_error": "RuntimeError: x",
                           "model_failure": "MalformedResponseError: e"}
    assert bench_run.classify(res, None)[0] == "MODEL_FAILURE"
    res["model_failure"] = None
    assert bench_run.classify(res, None)[0] == "INFRA_ERROR"
    # A transport error still wins: an Ollama timeout is infrastructure, not the model's fault.
    res.update(model_failure="x", usage={"errors": ["timeout"]})
    assert bench_run.classify(res, None)[0] == "INFRA_ERROR"


def test_local_model_info_refuses_oversized_context(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.request

    def fake(ctx: int) -> Any:
        replies = {"/api/tags": {"models": [{"name": "qwen2.5-coder-3b-32k:latest", "digest": "abc", "size": 1}]},
                   "/api/show": {"parameters": f"num_ctx                        {ctx}",
                                 "details": {"quantization_level": "Q4_K_M"},
                                 "model_info": {"qwen2.context_length": 32768}},
                   "/api/version": {"version": "0.0.0"}}

        def urlopen(req: Any, timeout: float = 0) -> Any:
            path = "/" + req.full_url.split("/", 3)[3]
            return io.BytesIO(json.dumps(replies[path]).encode())
        return urlopen

    monkeypatch.setattr(urllib.request, "urlopen", fake(32768))
    info = bench_run.local_model_info(LOCAL, "http://127.0.0.1:11434")
    assert (info["digest"], info["num_ctx"], info["quantization"]) == ("abc", 32768, "Q4_K_M")
    monkeypatch.setattr(urllib.request, "urlopen", fake(64000))
    with pytest.raises(SystemExit, match="exceeds"):
        bench_run.local_model_info(LOCAL, "http://127.0.0.1:11434")


@needs_sandbox
def test_local_end_to_end_with_fake_model(tmp_path: Path) -> None:
    """Whole local run with the fake transport: every call pinned to the local model and endpoint."""
    good = "HumanEval/34"
    hooks = _hooks(tmp_path, {"code": {PROBLEMS[good]["entry_point"]: _canonical(good)}})
    args = ["--out", str(tmp_path / "run"), "--model", LOCAL, "--sample", str(SAMPLE), "--seed", str(SEED),
            "--test-hooks", str(hooks), "--allow-dirty", "--cap-usd", "0.01", "--plus-dataset", ""]
    assert bench_run.main(args) == 0
    man = json.loads((tmp_path / "run" / "manifest.json").read_text())
    assert man["experiment"] == "local" and man["settings"]["seed"] == 20261226
    assert man["settings"]["timeout"] == 300.0 and man["driver_timeout_s"] == bench_run.LOCAL_DRIVER_TIMEOUT_S
    calls = _calls(tmp_path)
    assert calls and {c["model"] for c in calls} == {LOCAL}
    recs = [json.loads(x) for p in (tmp_path / "run" / "units").rglob("calls.jsonl") for x in p.read_text().splitlines()]
    assert recs and {r["api_base"] for r in recs} == {"http://127.0.0.1:11434"}
    assert sum(r["cost_usd"] for r in recs) == 0.0
    rows = {(r["mode"], r["task_id"]): r for r in _rows(tmp_path)}
    assert rows[("hydrameda", good)]["outcome"] == "SCORED" and rows[("baseline", good)]["official_status"] == "PASS"
    assert rows[("hydrameda", good)]["stopped_at"]


def test_local_timeout_scales_with_requested_output(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    def complete(**kw: Any) -> Any:
        sent.append(kw)
        return _resp(10, 5)

    m = _local_meter(tmp_path, complete,
                     timeout=300.0, min_output_tokens_per_s=5.0)
    for mt in (4096, 8192):
        m(model=LOCAL, messages=[{"role": "user", "content": "x"}], max_tokens=mt)
    assert [k["timeout"] for k in sent] == [300.0 + 4096 / 5, 300.0 + 8192 / 5]
    assert m.records[1].timeout_s == 300.0 + 8192 / 5
    # Cloud settings (no rate) keep the flat timeout.
    (tmp_path / "cloud").mkdir()
    c = _meter(tmp_path / "cloud", complete)
    c.settings["timeout"] = 120.0
    c(model="m/x", messages=[{"role": "user", "content": "x"}], max_tokens=8192)
    assert sent[-1]["timeout"] == 120.0


@needs_sandbox
def test_only_runs_a_subset_then_resume_finishes(tmp_path: Path) -> None:
    ids = bench_run.select_tasks(PROBLEMS, SAMPLE, SEED)
    hooks = _hooks(tmp_path, {})
    assert _run(tmp_path, hooks, "--mode", "baseline", "--only", ids[0]) == 0
    assert [r["task_id"] for r in _rows(tmp_path)] == [ids[0]]
    assert json.loads((tmp_path / "run" / "manifest.json").read_text())["task_ids"] == ids  # list unchanged
    with pytest.raises(SystemExit, match="outside the frozen list"):
        _run(tmp_path, hooks, "--resume", "--only", "HumanEval/0")
    assert _run(tmp_path, hooks, "--resume") == 0
    assert [r["task_id"] for r in _rows(tmp_path)] == ids  # first task not repeated
