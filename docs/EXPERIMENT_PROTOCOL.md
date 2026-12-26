# Experiment protocol: Hydrameda on HumanEval (official tests)

Status: **protocol frozen, not yet run.** The 10-task pilot was stopped before any model call on
2026-12-26 because neither account could take the run (§9). No result in this document comes from
the new runner with a real model.

## 1. Question

Does Hydrameda's pipeline (specification, generation, independent verification, up to 3 repairs)
produce more officially correct HumanEval solutions than the same model asked once, and how often does
Hydrameda's own verification accept code that the official tests reject?

## 2. Frozen code

* The protocol and runner are frozen at the commit that adds this file
  (`git log -1 --format=%H -- docs/EXPERIMENT_PROTOCOL.md`).
* `evaluation/bench_run.py` refuses to start if tracked files are modified. It records `git rev-parse HEAD`
  in the run's `manifest.json`, and `--resume` refuses if HEAD has changed.
* Dataset: official `HumanEval.jsonl.gz` from openai/human-eval, SHA-256
  `b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef`, committed under
  `benchmarks/official/humaneval/` with its MIT license. The SHA is checked on every load.

## 3. Conditions

| | Hydrameda | Baseline |
|---|---|---|
| Model | one model for every role; no fallback chain | same model |
| Prompt | official `prompt` + entry point, asking for `module.py` and the model's own tests (`bench_driver.hydrameda_prompt`) | official `prompt` + entry point, asking for one Python code block (`bench_driver.baseline_prompt`) |
| Attempts | Hydrameda's normal graph: architect (≤3 spec attempts), coder (1), repairer (≤3) | one call |
| Hydrameda verdict | ACCEPT = the graph reached the human consolidation gate with `verification_passed=True`; anything else is REJECT | none |
| Official score | official `check()` in the Docker sandbox | same |
| Coder backend | default (`llm`), not OpenCode | n/a |

**Model settings (pinned in `manifest.json`):**
* Model `cerebras/gpt-oss-120b` (default; `groq/openai/gpt-oss-120b` is also priced).
* Temperature 0.1 for every call, overriding the per-role defaults. Request timeout 120 s.
* `num_retries=0` inside the model client; `max_tokens` as each node sets it (architect 4096, coder and repairer 8192, baseline 8192).
* Every `HYDRAMEDA_<ROLE>_MODEL` is set to the single pinned model, so the router's fallback chain has one entry.
  The metering wrapper refuses any call to a different model string.

**Approval.** The specification gate uses the existing product policy `trusted_policy=eval_harness`.
The runner sets `require_consolidation_approval=True`, so verified code stops at the human consolidation
interrupt. The verdict is recorded there and the interrupt is **never resumed**. Nothing is committed to the
task repo, and no auto-approval was added to the product.

## 4. Isolation and leakage controls

Each (task, condition, attempt) runs in a new process with a new directory outside the repository:
* `hroot/`: `HYDRAMEDA_ROOT`. Holds LanceDB, worktrees, `state.db` checkpoints and the experience store, all empty at start.
* `vault/`: an empty `OBSIDIAN_VAULT_PATH`. Hydrameda seeds its standard invariants note, identically for every task.
* `repo/`: a new empty git repository.

Only the embedding model weights (`.fastembed_cache`) are shared, by symlink, with `HF_HUB_OFFLINE=1`.

The driver receives a task file with only `task_id`, `prompt` and `entry_point`, and it refuses any other field.
Official tests and canonical solutions never reach the driver process. Official scoring runs in the
orchestrator after the driver has exited, and results are never written into a task directory.

The child environment is an allowlist: PATH, HOME, locale, Docker variables and the pinned provider's key only.

**Tests:** `tests/test_bench_runner.py`.
* The leak test inspects every prompt sent to a fake model and fails on any official assert line,
  `def check(candidate)`, `METADATA`, the canonical body, scorer output, or an earlier task's output.
* It is mutation-checked: adding the official test to the prompt makes it fail.

## 5. Outcomes and metrics

Per (task, condition): `SCORED`, `INFRA_ERROR` or `BUDGET_STOP`. Official status is one of PASS, FAIL,
WRONG_INTERFACE, TIMEOUT or MISSING_CODE. SANDBOX_ERROR is treated as INFRA_ERROR.

| Metric | Definition (over SCORED tasks) |
|---|---|
| Official pass rate | official PASS ÷ scored, per condition |
| False accept rate | Hydrameda ACCEPT and official not-PASS ÷ official not-PASS |
| False reject rate | Hydrameda REJECT and official PASS ÷ official PASS |
| Cost | Σ provider-reported usage × official price; calls without usage, or failures that may have been billed, are charged at their worst case |
| Time | wall-clock per task including verification; official scoring time excluded |

A Hydrameda REJECT with no code is official MISSING_CODE, which counts as not-PASS.

**Confidence intervals:** 95% Wilson score intervals for every rate (`bench_run.wilson`). For the paired
Hydrameda-vs-baseline comparison on the same tasks, report the discordant pairs and an exact McNemar test.
With 164 tasks, a ±7 percentage-point interval is typical near 50%. The false-accept rate's denominator is the
number of official failures, which may be small, and its interval must be reported with it.

## 6. Infrastructure errors

* **Never counted as wrong code:** rate limits, timeouts, connection, authentication or billing errors,
  provider 5xx, context-length refusals, verifier infrastructure failures, driver crashes and the 30-minute
  driver timeout. Any model-call error in a task makes the whole task INFRA_ERROR, because a REJECT caused by a
  failed call says nothing about the code.
* `--resume` skips finished tasks. `--resume --retry-infra` re-runs INFRA_ERROR tasks as a new attempt in a
  new directory; the old attempt is kept.
* Report the count of INFRA_ERROR tasks per condition and the final number never scored. Do not drop tasks silently.
* If more than 5% of tasks are never scored, report results as incomplete.

## 7. Spending cap

`--cap-usd` is mandatory.
* Before each call, the worst-case cost (every input byte counted as a token, plus `max_tokens` output, at the
  official price) is reserved in a file-locked ledger shared by all task processes. A call that would exceed
  the cap is refused unsent, and the run stops with BUDGET_STOP.
* Prices come from the official model pages, read 2026-12-26 (`evaluation/bench_meter.PRICES`):
  * Cerebras gpt-oss-120b: $0.35/M input, $0.75/M output (<https://inference-docs.cerebras.ai/models/openai-oss>).
  * Groq gpt-oss-120b: $0.33/M input, $0.71/M output (<https://console.groq.com/docs/model/openai/gpt-oss-120b>).

## 8. Limitations

* **Training contamination:** HumanEval has been public since 2021 and is likely in gpt-oss-120b's training
  data. Absolute pass rates may overstate capability. The Hydrameda-vs-baseline difference and the
  false-accept rate are less affected, because both conditions share the model.
* **One model, one temperature, one sample per task:** no pass@k, no estimate of run-to-run variance.
* **HumanEval is small, single-function Python:** it does not exercise Hydrameda's multi-file or repository features.
* **Hydrameda writes its own tests,** so ACCEPT means "passes self-written tests plus static checks plus
  semantic compliance", which is exactly what the false-accept rate measures.
* **Provider-side changes** to price, model weights or limits during a run are not controlled. The manifest
  records the date and price used.
* SecurityEval and the custom repo tasks have no official tests, and this protocol makes no correctness claim for them.

## 9. Pilot status (2026-12-26)

The pilot (10 tasks, seed `20261226`, both conditions, cap $1) was **not run**.
* **Groq:** the documented limit for gpt-oss-120b on this account is 8K tokens/minute, and an architect request
  is about 10K tokens (`benchmark_rerun.log`). The request cannot fit, so the run was stopped before spending.
* **Cerebras:** one probe call (16 max tokens) was refused with HTTP 402: *"Payment required to access this
  resource. Visit your billing tab."* The account has no credit. Provider charge: $0. The ledger conservatively
  shows $0.000045, because 402 was not yet classified as unbilled; it is now (`classify_error` → `billing`,
  with a regression test). Record: `~/hydrameda-bench/pilot-2026-12-26-probe/`.

The task list is fixed in advance:
`python3 -c "import sys; sys.path.insert(0,'.'); from evaluation.bench_run import select_tasks, DATASET; from evaluation.humaneval_official import load_problems; print(select_tasks(load_problems(DATASET), 10, 20261226))"`

## 10. Earlier offline re-score (for reference; see docs/BENCHMARK_VALIDITY.md)

Saved code from the historical runs, scored offline against the official tests. The combined30 prompts
**contained the official tests** (BENCHMARK_VALIDITY §7), so those rows are not valid HumanEval results.

| Run | Prompts | Tasks | Graded | Official PASS | Hyd ACCEPT / Off FAIL | Hyd REJECT / Off PASS | Missing code | False accept rate | False reject rate |
|---|---|---|---|---|---|---|---|---|---|
| combined30 (2026-11-04) | official prompt **+ official tests (leaked)** | 10 (HumanEval/0–9) | 10 | 10 | 0 | 0 | 0 | 0/0, undefined | 0/10 |
| mini5 (2026-11-12) | paraphrased, no tests | 2 (HumanEval/0, /1) | 1 | 1 | 0 | 0 | 1 | 0/0, undefined | 0/1 |

## 11. Commands

```bash
.venv/bin/python evaluation/bench_run.py --out ~/hydrameda-bench/pilot-<date> --model cerebras/gpt-oss-120b --cap-usd 1 --sample 10 --seed 20261226
```
```bash
.venv/bin/python evaluation/bench_run.py --out ~/hydrameda-bench/pilot-<date> --resume --retry-infra
```
Outputs: `manifest.json` (written before the first call), `results.jsonl`, `summary.json`, `ledger.json`.
Each unit also holds `units/<mode>/<task>-a<n>/{task.json,calls.jsonl,result.json,driver.log}`, where
`calls.jsonl` has every prompt, response, token count and cost.
