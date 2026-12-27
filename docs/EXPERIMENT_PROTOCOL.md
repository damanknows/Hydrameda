# Experiment protocol: Hydrameda on HumanEval (official tests)

Status: **amended 2026-12-26 before the pilot** to add HumanEval+ as a secondary scorer (§5a).
The pilot version is the commit that adds §5a (`git log -1 --format=%H -- docs/EXPERIMENT_PROTOCOL.md`).
Pilot results, if any, are in §12.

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
| Official status values | PASS, FAIL, WRONG_INTERFACE, TIMEOUT, MISSING_CODE (all but PASS count as failure); HumanEval+ adds PLUS_INVALID (excluded) |
| Cost | Σ provider-reported usage × official price; calls without usage, or failures that may have been billed, are charged at their worst case |
| Time | wall-clock per task including verification; official scoring time excluded |

A Hydrameda REJECT with no code is official MISSING_CODE, which counts as not-PASS.

**Confidence intervals:** 95% Wilson score intervals for every rate (`bench_run.wilson`). For the paired
Hydrameda-vs-baseline comparison on the same tasks, report the discordant pairs and an exact McNemar test.
With 164 tasks, a ±7 percentage-point interval is typical near 50%. The false-accept rate's denominator is the
number of official failures, which may be small, and its interval must be reported with it.

## 5a. Secondary scorer: HumanEval+ (added before the pilot)

* **Dataset:** EvalPlus `HumanEvalPlus-OriginFmt.jsonl.gz`, release v0.1.10, SHA-256
  `daa7661c8189924068069b0872a440b491edb60f8bdf431d5957adc88d18bae5`, Apache-2.0, vendored in
  `benchmarks/official/humanevalplus/`. It covers the same 164 problems with many more test inputs.
* **Role:** the original HumanEval tests stay **primary**; HumanEval+ is **secondary**. Both run on the
  identical saved code, after Hydrameda's verdict is final, in the same sandbox.
* **Limits:** HumanEval+ needs a 600 s run limit, 1 GB memory, 128 MB replies and exact big integers.
  Its tests import numpy, which the image lacks, so the trusted runner loads `evaluation/np_shim.py`
  (`allclose` only, no broadcasting, so stricter than numpy).
* **Validation:** 163/164 canonical solutions pass
  (`benchmarks/rescore/2026-12-26/canonical_validation_plus.json`). `HumanEval/32` fails for every solution,
  because the dataset's `check()` unpacks a float (`_poly(*candidate(*inp), inp)`). It is recorded as
  `PLUS_INVALID` and excluded from HumanEval+ counts. Original HumanEval canonical solutions still pass
  164/164 with the amended runner.
* **Leakage:** the model never sees HumanEval+ data. The driver only receives the original prompt.
  The leak test also checks HumanEval+ helper code, input and expected-output lists, and the canonical
  solution (mutation-checked).

**Definitions, per scorer S ∈ {HumanEval, HumanEval+}** (over tasks SCORED under S):

| | S = PASS | S ≠ PASS |
|---|---|---|
| Hydrameda ACCEPT | true accept | **false accept** |
| Hydrameda REJECT | **false reject** | true reject |

* False accept rate(S) = false accepts ÷ (tasks with S ≠ PASS).
* False reject rate(S) = false rejects ÷ (tasks with S = PASS).
* A task can be a true accept under HumanEval and a false accept under HumanEval+. Such cases are reported
  individually, since they are exactly the weak-test cases HumanEval+ exists to catch.

**How many official failures a useful interval needs.** The false-accept rate's denominator is the
number of officially failing solutions, not 164. Wilson 95% half-widths (`bench_run.wilson`):

| Official failures | true rate ≈ 10% | ≈ 30% | ≈ 50% |
|---|---|---|---|
| 8 | ±0.22 | ±0.26 | ±0.28 |
| 20 | ±0.14 | ±0.19 | ±0.20 |
| 30 | ±0.11 | ±0.16 | ±0.17 |
| 60 | ±0.08 | ±0.11 | ±0.12 |
| 100 | ±0.06 | ±0.09 | ±0.10 |

* **≥ 30 official failures** are needed for a half-width near ±0.15, which is the minimum this protocol
  calls useful. **≥ 60** give about ±0.10.
* At a ~95% pass rate, 164 tasks yield only ~8 failures, so the result would be uninformative (±0.22–0.28).
  HumanEval+ typically lowers pass rates by several points, which adds failures. If even HumanEval+ yields
  fewer than 30, the false-accept rate is reported as "insufficient failures", with its interval, and no
  rate is claimed.
* The same rule applies to the false-reject rate, whose denominator is the number of official passes.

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
* Before the first task, `bench_run.probe` makes one 16-token call charged to the same ledger. It stops the
  run (exit 4) on any error, including HTTP 402, or if the provider's tokens-per-minute limit header is
  missing or below 18,192 (a 10K request plus its 8,192-token output reservation).
* Pilot cap: $0.99 total, probe included.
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
.venv/bin/python evaluation/bench_run.py --out ~/hydrameda-bench/pilot-<date> --model cerebras/gpt-oss-120b --cap-usd 0.99 --sample 10 --seed 20261226
```
```bash
.venv/bin/python evaluation/bench_run.py --out ~/hydrameda-bench/pilot-<date> --resume --retry-infra
```
Outputs: `manifest.json` (written before the first call), `results.jsonl`, `summary.json`, `ledger.json`.
Each unit also holds `units/<mode>/<task>-a<n>/{task.json,calls.jsonl,result.json,driver.log}`, where
`calls.jsonl` has every prompt, response, token count and cost.

## 12. Pilot attempt 2 (2026-12-26): stopped at the probe, $0 spent

* **Frozen version:** `bbfaf9d`, clean tree. Run directory: `~/hydrameda-bench/pilot-2026-12-26/`.
  The manifest, probe and ledger are copied to `benchmarks/pilot/2026-12-26/`.
* **Fixed list:** HumanEval/19, 25, 28, 40, 52, 76, 96, 103, 110, 133 (seed `20261226`).
* **Probe:** one 16-token call to `cerebras/gpt-oss-120b` returned HTTP 402, *"Payment required to access this
  resource. Visit your billing tab."* (`error_kind=billing`). The ledger records `spent_usd: 0.0`, 1 call, 0 refused.
  No task call was made.
* **Runner fix found while stopping:** a failed probe would have been skipped on `--resume`. Fixed in the next
  commit, which becomes the frozen pilot version: a failed probe is re-run and the old record kept as
  `probe.failed-N.json`. No Hydrameda prompt or logic changed.
* Because `--resume` refuses when HEAD differs from the manifest, the next pilot starts in a **new** run directory.


## 13. Separate experiment: local model (written 2026-12-27, before any local run)

This is a **different experiment** from the Cerebras one. Its results are never pooled, averaged or
compared in one table row with cloud results; every report keeps them in separate tables.

* **Model:** `ollama_chat/qwen2.5-coder-3b-32k`, the local Ollama tag from the adapter plan §8, for every
  role (architect, planner, coder, repairer, reviewer, analyzers) and for the baseline. Same code, same
  prompts, same graph as the cloud experiment; only the model differs.
* **Context:** `num_ctx 32768`, the length the model was trained for. The runner reads `num_ctx` and the
  trained `context_length` from Ollama and refuses to start if either is above 32,768.
* **No cloud path, enforced:**
  - The meter refuses (and never sends) any call that names another model or a non-loopback endpoint
    (`PinViolation`, outcome `CONFIG_STOP`, the run stops). It strips any `api_key` and forces
    `api_base=http://127.0.0.1:11434`.
  - The task process gets no `*_API_KEY` at all, even if one is present in the shell or `.env`.
  - Every role's router chain is the single local model.
  - Tests: `tests/test_bench_runner.py::test_local_*`.
* **Recorded in the manifest:** Ollama tag, digest, size, quantization (Q4_K_M), parameter count, `num_ctx`,
  trained context length, Ollama version, endpoint, CPU, logical CPUs, RAM, GPUs and kernel. `--resume`
  refuses if the digest has changed.
* **Settings:** `temperature 0.1`, `seed 20261226`. Per-call timeout = 300 s + `max_tokens` / 5 tokens/s
  (4096 → 1,119 s, 8192 → 1,938 s). Per-task driver timeout 10,800 s. CPU-only inference measured 9–12
  output tokens/s and about 70 prompt tokens/s on 2026-12-27. (First version: a flat 900 s; see §14.)
  `seed` makes reruns closer, not bit-identical: CPU thread scheduling can still change results.
* **Truncation:** every call records `finish_reason`. `output_truncated` is set when the model stopped
  at `max_tokens`. `prompt_truncation_suspect` is set when the prompt plus the requested output does not
  fit in 32,768 tokens (Ollama silently drops the start of such prompts). Both are counted per task and
  reported; they are not INFRA_ERROR.
* **Model failures are not INFRA_ERROR:**
  - `MODEL_FAILURE` means the pipeline crashed on the model's own output (empty, unparsable or
    schema-invalid). It has no Hydrameda verdict, is never retried and is reported on its own.
  - A baseline reply with no code is scored as written (it fails the official tests) and flagged
    `model_failure`.
  - INFRA_ERROR stays limited to Ollama being down, timeouts, verifier or Docker failures, and driver
    crashes not caused by model output. Only these are retried.
* **Cost:** $0 in provider charges. The ledger still runs, with `--cap-usd 0.01`, and must end at $0.00.
* **Order:** HumanEval/19 first, both modes. If that one task takes more than 30 minutes in total, the
  local pilot stops there. Otherwise the same fixed list as the cloud pilot runs, in a new directory.
* **Expectation stated in advance:** a 3B model is expected to score well below gpt-oss-120b. The local
  experiment measures how the pipeline behaves with a weak local model; it is not a capability claim.

The commit that adds this section is the new frozen version for **both** pilots (local and Cerebras).
Earlier run directories cannot be resumed under it.

## 14. Local pilot attempt 1 (2026-12-27): stopped, runner timeout too short

* **Frozen version:** `330668b`. Run directory: `~/hydrameda-bench/local-pilot-2026-12-27/` (kept unchanged).
  The record is copied to `benchmarks/pilot/2026-12-27-local-attempt1/`.
* **HumanEval/19:** 23 minutes for both modes (Hydrameda 1,348 s, baseline 28 s).
  - Hydrameda: the architect call used all 4,096 output tokens (444 s, `finish_reason=length`). The coder
    call (`max_tokens 8192`) then hit the flat 900 s per-call timeout. Outcome INFRA_ERROR (`timeout`).
  - Baseline: one call, 309 output tokens, 26 s, scored normally.
* **Why it stopped:** at ~9 tokens/s an 8192-token reply needs about 15 minutes, so every Hydrameda task
  would have timed out at the same step. That is a runner setting chosen by me, not model behaviour. The
  run was stopped while HumanEval/25 was in progress; that unfinished unit has no result row.
* **Fix (next commit, the new frozen version for both pilots):** per-call timeout scales with
  `max_tokens` (§13), per-task limit 3 h, and `--only` runs a subset of the frozen task list so HumanEval/19
  can be timed alone. No Hydrameda prompt or logic changed.
* The Cerebras probe at `330668b` returned HTTP 402 again (`~/hydrameda-bench/cerebras-pilot-2026-12-27/`,
  $0.00, no task call).

## 15. Local pilot attempt 2 (2026-12-27): HumanEval/19 only. Verdict: not suitable

Frozen version `04719d0`, clean tree. The record is in `benchmarks/pilot/2026-12-27-local-attempt2/`.

* **First try interrupted.** Run directory `local-pilot-2026-12-27b`. The laptop was powered off from the
  desktop at 02:20:18 (`journalctl`: *poweroff requested from client 'plasma-shutdown'*), 5 minutes into
  the first model call. No call completed, so there is no result row. Kept in `interrupted-poweroff/`.
* **Rerun.** Directory `local-pilot-2026-12-27c`, same commit, no code change, sleep inhibited.

| Call | Role | max_tokens | Time | Timeout | In tok | Out tok | finish_reason | Error |
|---|---|---|---|---|---|---|---|---|
| 0 | architect | 4096 | 522 s | 1,119 s | 1,699 | 4,096 | length | none |
| 1 | coder | 8192 | 1,870 s | 1,938 s | 5,032 | 8,192 | length | none |
| 2 | repairer | 8192 | 1,939 s | 1,938 s | none | none | none | timeout |
| 3 | repairer | 8192 | 1,939 s | 1,938 s | none | none | none | timeout |
| 4 | repairer | 8192 | 1,939 s | 1,938 s | none | none | none | timeout |
| baseline | one shot | 8192 | 42 s | 1,938 s | 172 | 309 | stop | none |

* **Hydrameda:** 8,224 s in total. The pipeline stopped at `FAILED`:
  - technical verification failed on `syntax_validation` in all 4 verifier runs;
  - semantic compliance failed; specification fidelity passed;
  - repair count 3.
  Pipeline verdict REJECT. Runner outcome INFRA_ERROR, because model calls timed out (the rule in §13:
  any transport error makes the row INFRA_ERROR). There is no official score.
* **Cause.** Both completed calls fell into a repetition loop: ever longer `assert sort_numbers(...)`
  lines until `max_tokens`. The spec reply is 19 KB and the coder reply is 39 KB. The truncated code
  cannot parse. The repair calls then timed out while generating; the coder call ran at 4.4 tokens/s,
  below the 5 tokens/s floor assumed in §13.
* **Baseline:** 42 s, official FAIL and HumanEval+ FAIL (`candidate raised KeyError`). It gave the same
  309-token reply and the same result in attempt 1, so the seed reproduces the baseline here.
* **Conclusion: not suitable.** On this hardware, `qwen2.5-coder-3b-32k` cannot produce a final
  Hydrameda verdict for this task within 45 minutes; it did not produce one at all. The other 9 tasks
  were not run. This is a statement about this model on this CPU-only laptop. It measures nothing
  about Hydrameda's false accept or false reject rate.
* **Classification gap (reported, not fixed).** The timeouts here are caused by the model's own
  runaway output, yet the row is INFRA_ERROR, and `--retry-infra` would retry it. Under the current
  rule, a degenerate model can never produce a scored row.
* **Resume gap (reported, not fixed).** `--resume` of a run interrupted mid-task tries to recreate
  the same `-a1` unit directory and fails (`prepare_unit` without `exist_ok`). A new run directory was
  used instead.
