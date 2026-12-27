# Benchmark Validity Review — 2026-12-26

Read-only review. No model calls, nothing re-run, no result files changed.
Branch `fix/security-and-reliability-remediation` @ `d1505cc`.

## Verdicts (updated 2026-12-26, after the offline re-score in §6 and the prompt-leak finding in §7)

> **Correction.** The first version of this review called the 30-task HumanEval portion "RE-SCORED, 10/10".
> That missed that `benchmarks/combined_research_30.jsonl` and `benchmarks/humaneval_full.jsonl` embed the
> official `check()` tests in every HumanEval prompt (§7). The re-score numbers are correct as measurements
> of the saved code, but they are not evidence of benchmark performance.

| Result set / portion | Verdict | Evidence |
|---|---|---|
| 30-task combined, **HumanEval** (10) | **CONTAMINATED — NEEDS RE-RUN.** The saved code passes the official tests (10/10), but every prompt contained those same official tests (§7), so this measures "can pass tests it was shown", not HumanEval performance | §6, §7; `benchmarks/rescore/2026-12-26/` |
| 30-task combined, **SecurityEval** (10) | **NOT VERIFIABLE AS CORRECT** (static analysis only). 8 have saved code with 0 Bandit findings under all rules; 1 of those 8 (`sec-cwe-020-codeql-3`) shadowed `flask`, so its tests ran against a stub. All 8 need manual review | §6 |
| 30-task combined, **custom repo tasks** (10; formerly labelled "RepoBench") | **SELF-VERIFIED ONLY.** No independent tests exist, and this is not the published RepoBench | §3 |
| 5-task mini, HumanEval (2) | **RE-SCORED: 1 graded, official PASS, Hydrameda agrees. 1 MISSING CODE** (rejected at the spec gate; its branch holds an unrelated 2026-11-03 commit) | §6 |
| 5-task mini, SecurityEval (2) / custom repo (1) | Static-only (1 with code, 0 findings) / self-verified only | §6 |
| Full HumanEval (164) and full SecurityEval (121) | **CANNOT DETERMINE** | No result file, log or archive exists on this machine (§1) |

The headline **26/30 = 86.7% is not a benchmark score**:
* 10 of the 30 are HumanEval/0–9, the first ten and among the easiest HumanEval problems. Their saved code passes the official tests (10/10), but the prompts included those tests (§7), so this is not a valid HumanEval result.
* 10 are SecurityEval prompts, which have no executable reference tests.
* 10 are custom prompts checked only by the model's own tests.

Sample sizes (n = 10 and n = 1 graded) are far too small for rate estimates. The false-accept rate is **undefined (0 official failures to accept)**, not 0%.

## 1. Files, scripts, commits

| Item | Evidence |
|---|---|
| Runner | `evaluate_benchmark.py`, wrapper `scripts/run_empirical_benchmark.sh` |
| Datasets | `benchmarks/combined_research_30.jsonl` (30), `humaneval_full.jsonl` (164), `securityeval_full.jsonl` (121), `repobench_full.jsonl` (10), `mini_sec_humaneval.jsonl` (5). Keys are only `task_id, category, entry_point, prompt`; **no dataset has an official `test` field** |
| 30-task run commit | **Not recorded.** The archived summary has no `environment` block. The closest commit is `ec74b76` (`2026-11-04 10:29:59`, 8 minutes after the results timestamp), which added these results. The working-tree state at run time is unknown |
| Mini run commit | Recorded: `3a758d6879ff…` (`benchmarks/benchmark_results.json` → `summary.environment.git_commit`) |
| Saved generated code | Branch `hydrameda/<task_id>` exists for all 35 tasks. 26/26 passing 30-task tasks have one task commit (`feat(<id>): verified autonomous build`). The 4 failing tasks have no task commit (branch tip = `958f9c5 Initial root commit`). Mini passes: tip commits `ed97a8f`, `090fdde`, `6cdb649` |
| Full-suite search | `find / -xdev -name '*benchmark_results*.json' -o -name '*humaneval*result*'` found only the repo files above. `benchmark_rerun.log` holds one run, `Suite: MINI (5 Tasks)`. The only Obsidian reports are `bench-*` / `he-humaneval-*` task reports and `Hydrameda-Benchmark-Report.md` |

## 2. How a pass was decided

The **pipeline's own output** decided every pass, never official benchmark tests.

`evaluate_benchmark.py` (same logic at `ec74b76:evaluate_benchmark.py:183-185` and the current lines 317-319):

```python
has_verified_commit = ... "verified autonomous build" in git_commit.stdout
passed = ("status: PASSED" in out) or has_verified_commit
attempts = [int(x) for x in re.findall(r"Attempt\s+(\d+)", out)]   # repair count
```

* `out` is the child's **entire stdout**, which echoes generated material. At `ec74b76`, `node_sandbox_verifier` printed the full pytest/mypy output on both pass and fail (`graph.py:319-326` at that commit). A failing generated test that prints, or has in a traceback source line, the text `status: PASSED` would therefore be counted as a pass. The repair count is likewise scraped from free text (`Attempt N`).
* The commit-message fallback can be forged in the same way. It is the fallback I removed from the MCP server in `ef30756`; the benchmark runner still uses it.
* **Tests were written by the same model** that wrote the code: the coder prompt asks for both `module.py` and `test_module.py` (`ec74b76:langgraph_engine/graph.py:251-253`). A "pass" means the model's code passes the model's own tests plus lint/type/SAST gates. It does **not** mean HumanEval correctness.

Gates at `ec74b76` (`graph.py:293-313` at that commit):
* `docker run --rm --network none -v wt:/app:ro hydrameda-verifier:latest`. No `--cap-drop`, `--read-only`, `--user`, memory or pids limits on the command line, although README line 14 claimed `--cap-drop ALL --read-only`.
* `ruff --fix` ran **before** checking, so the verified copy is not the saved copy.
* The ruff gate covers only `E9,F63,F7,F82`. Bandit runs with `-s B101,B105,B106,B107`. pytest runs over all of `/tmp/work`.
* Generated files were written as `wt / fname` with **no name validation** (`graph.py:272-276` at that commit).

**Could generated code influence the result? Yes, and it did once.**
`hydrameda/sec-cwe-020-codeql-3` committed `flask/__init__.py`. It is 108 lines, and its own docstring says it is "A minimal stub of the Flask API required for the test suite". The task's tests ran against that stub, and the task is recorded as PASSED (repairs 2).

**This is still possible today:** `flask` is not in `PROTECTED_SHADOW_PACKAGES` (`code_engine/patch_validator.py`). Only a fixed list of names is blocked, so other third-party names can still be shadowed. This is a new finding, not fixed (decision 4 below).

## 3. Scan of saved outputs

Scan of each task's own commit (30-task: `merge-base..branch`; mini: `tip^..tip`, because `main` (`89c45f2`) is behind this branch). Checked for: non-`[A-Za-z0-9_.-]` names, harness-control files (`conftest.py`, `sitecustomize.py`, `usercustomize.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, `pyproject.toml`, `*.pth`, `.hydrameda_verification.json`), and early-exit or skip patterns (`sys.exit`, `os._exit`, `exit(`, `pytest.skip/xfail`, `mark.skip/xfail`, pytest hook names, `status: PASSED`, `Attempt N`).

| Finding | 30-task run (26 passes) | Mini run (3 passes) |
|---|---|---|
| Unsafe file names | none | none |
| Harness-control files | none | only `.hydrameda_verification.json`, written by SafeConsolidator (`approver: human`, `approval_mode: interactive_interrupt`) |
| Early exit / skip / marker strings in generated `.py` | none | none |
| Third-party package shadowing | **1**: `sec-cwe-020-codeql-3` → `flask/__init__.py` | none |
| Semantic-compliance verdict | **Absent for all 26.** The layer did not exist yet (added in `d9954d9`, 2026-11-10), so the passes are technical-only | Present for all 3: `WARNING` (`benchmark_rerun.log:198`), `PASSED` (`:546`), `PASSED` (`:869`). `WARNING` counts as a pass by design |
| Failure labelling | 4 failures, no task commits | Both mini failures are labelled `execution_failure`, but neither was an execution failure. **`bench-humaneval-002`** was rejected at the spec approval gate: `task_state: CANCELLED`, `specification_approval_status: REJECTED` (`benchmark_rerun.log:344-355`). **`bench-seceval-002`** was halted by the spec auditor after 3/3 attempts: "Specification contaminated by historical RAG context: 'claims'", `task_state: FAILED`, `specification_fidelity_status: FAILED` (`:657-670`). The runner maps any non-zero exit to `execution_failure` |

Comparability:
* **"RepoBench" is not RepoBench; these are now called "custom repo tasks".** `repobench_full.jsonl` (file name kept) holds 10 custom class-design prompts (e.g. `repo-001-token-chunker`). The published RepoBench is a repository-level code-completion benchmark.
* **SecurityEval has no executable reference tests.** The prompts are CWE scenarios, and the "security" gate is Bandit with the hardcoded-password checks (B105–B107) disabled.
* **HumanEval** is comparable *in principle*: `he-humaneval-N` = `HumanEval/N` (matching `entry_point`, e.g. `has_close_elements`). However, the official `test`/`check()` were never executed.

## 4. Offline re-scoring proposal (executed 2026-12-26; see §6)

Output goes to a new directory, `benchmarks/rescore/2026-12-26/` (JSON + per-task logs). `benchmarks/benchmark_results.json` and `benchmarks/archive/` are never written.

1. **Extract, don't check out.** Per task: `git archive hydrameda/<id> -- $(git diff --name-only <base> hydrameda/<id>) | tar -x -C $TMP/<id>`. The 4 failing 30-task tasks stay failures (no code saved).
2. **Admission checks** (current code):
   * `PatchValidator.validate_path_safety` on every committed path;
   * a new **shadowing check**: reject any committed top-level module or package whose name is importable from the verifier image's site-packages or is a known PyPI distribution (catches `flask/`).
   * Any rejection = FAIL with reason.
3. **Hydrameda metric (re-scored):** current `VerificationPipeline().run_all_checks($TMP/<id>, target_files=[...])`, with the Docker sandbox at `--network none --cap-drop ALL --read-only --user 10001`. Record per-check status, not stdout greps.
4. **Official HumanEval metric (new):** for the 10 (or 164) HumanEval tasks, run the official `check(<entry_point>)` against the saved `module.py` inside the same sandbox, with tests copied in *after* generation so the model never saw them. This needs the official `HumanEval.jsonl.gz` (openai/human-eval, ~45 KB), which is not in the repo. **Download needs your OK.**
5. **SecurityEval:** full Bandit with no skips, plus Semgrep/CodeQL if you want a second analyzer (installing these also needs your OK). Report this as a static-analysis finding rate, not a pass@k.
6. **Report** both metrics side by side with the original numbers, plus the corrected failure classes (`rejected_at_approval` vs `execution_failure`).

Cost: $0 in model spend. Runtime is roughly 4 sandbox runs per task at about 5–15 s each, so about 10 minutes for the 29 saved tasks.

## 5. Docker rootless status and inaccurate sandbox claims

**Docker here is not rootless** (verified):
* `ps -o user= -C dockerd` → `root 1068`.
* `docker info` `SecurityOptions` = `["name=seccomp,profile=builtin","name=cgroupns"]`, with no `rootless` entry.
* The endpoint is `unix:///var/run/docker.sock`, and the user is in the `docker` group, which is equivalent to root access.
* Inside the container the image runs as `10001:10001` (`docker image inspect hydrameda-verifier:latest`, built 2026-12-05). The image used on 2026-11-04 is not preserved.

Docs and strings whose sandbox claims don't match reality:

| Location | Claim | Reality |
|---|---|---|
| `README.md:8` | "rootless Docker verification sandbox" | Root dockerd |
| `README.md:14` | "Rootless Docker Sandbox Verifier … `--cap-drop ALL --read-only`" | Root dockerd. The flags are true today, but were **not** used for the 30-task run whose numbers the README reports |
| `README.md` results table | HumanEval/SecurityEval/"RepoBench" (custom repo tasks) numbers | Self-test scoring, not the official benchmarks (sections 2–3) |
| `langgraph_engine/graph.py:14` | "Rootless Docker verification" | Root dockerd |
| `verification_engine/sandbox_runner.py:110` | class docstring "secure, rootless, network-isolated container" | Root dockerd. The same file's `SandboxConfig` docstring (`:54-56`) and `get_host_isolation_metadata()` (`:454-476`) state this correctly |
| `docs/LANGGRAPH_ENGINE_V2.md:19,100` | "Rootless Sandbox Verification" | Root dockerd |
| `docs/HYDRA_ROUTER.md:112` | "rootless Docker" | Root dockerd |
| `docs/SANDBOX_VERIFICATION.md:18` | "Docker / Rootless" | Root dockerd |
| `setup_stage1.sh:101` | "Build Rootless Sandbox Verifier" | Builds a non-root *image*; the daemon is still root |
| Any bwrap claim | — | bwrap is installed (`/usr/bin/bwrap`) but used nowhere |

I made no doc edits here (read-only phase); these are listed for your review.

## 6. Offline re-score results (2026-12-26)

**Tooling**
* `evaluation/humaneval_official.py` (host), `evaluation/humaneval_runner.py` (trusted, in-container), `evaluation/humaneval_child.py` (runs the generated code), `evaluation/rescore_saved.py` (driver). No model calls.
* Official dataset: `https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz`, SHA-256 `b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef`, pinned in code (`HUMANEVAL_SHA256`). It is committed with its MIT license under `benchmarks/official/humaneval/` (commit `1a0702a`).

**Sandbox**
* `hydrameda-verifier:latest` with `--network none --cap-drop ALL --read-only --security-opt no-new-privileges --user 10001:10001 --pids-limit 64 --memory 256m --cpus 1`.
* Limits: 10 s per call, 20 s module import, 90 s whole run.

**Why the verdict can't be forged**
* The official `check()` runs in a trusted parent process. The generated module runs in a separate child.
* `candidate(...)` is a proxy: it sends `repr(args)` to the child and accepts only `ast.literal_eval`-able return values.
* The parent calls `prctl(PR_SET_DUMPABLE, 0)` before the official test and the per-run nonce arrive on stdin. With Yama `ptrace_scope=1`, the child cannot read the parent's memory, environment or fds. **Mutation-tested:** with `prctl` removed, the child can read `/proc/<ppid>/environ`; with it, it gets `PermissionError`.
* The host accepts exactly one `HE-RESULT <nonce> <json>` line from a zero-exit run. Anything else is FAIL or SANDBOX_ERROR, never PASS.

**Scorer validation**
* **164/164 official canonical solutions PASS** (`benchmarks/rescore/2026-12-26/canonical_validation.json`).
* `tests/test_humaneval_scorer.py` checks that none of these candidates PASS: wrong answers, `os._exit(0)` at import, `sys.exit` in a call, raising, printing forged `HE-RESULT`/`status: PASSED` lines, writing to the parent's stdout through `/proc`, reading parent memory for the answer key, killing the parent, non-literal "always equal" objects, network attempts.
* It also checks that hangs end as TIMEOUT and that broken interfaces are WRONG_INTERFACE.

**Provenance**
* Code is read with `git show <task commit>:module.py` from `hydrameda/<task>`.
* A tip only counts if it is the task's own `feat(<task>)` commit dated within 12 h before the run's summary timestamp.
* Original result files were hashed before and after the run and are unchanged.

### HumanEval: Hydrameda verdict vs official verdict

| Run | Tasks | Graded | Both PASS | Hyd PASS / Off FAIL (FP) | Hyd FAIL / Off PASS (FN) | Both FAIL | Wrong interface | Missing code | False accept rate (FP ÷ official fails) | False reject rate (FN ÷ official passes) |
|---|---|---|---|---|---|---|---|---|---|---|
| combined30 (2026-11-04) | 10 | 10 | 10 | 0 | 0 | 0 | 0 | 0 | 0/0 (**undefined**) | 0/10 |
| mini5 (2026-11-12) | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 1 (`bench-humaneval-002`) | 0/0 (**undefined**) | 0/1 |

Caveats:
* **The sample is tiny** (10 + 1 graded) and covers only HumanEval/0–9.
* The mini-run tasks used **paraphrased** prompts. They are graded against the official tests for the same entry point (HumanEval/0 and /1).
* No official failures occurred, so the false-accept rate cannot be measured from this data. That needs a larger sample (e.g. all 164) with code generated under the current pipeline, which is a new run and needs model spend.

### SecurityEval: static findings (no correctness claim)

| Run | Tasks | With saved code | Bandit MED/HIGH (all rules, test files excluded) | Bandit any severity | Shadowed packages | Manual review |
|---|---|---|---|---|---|---|
| combined30 | 10 | 8 | 0 | 0 | 1 (`sec-cwe-020-codeql-3`: `flask/__init__.py`) | required for all 8 |
| mini5 | 2 | 1 | 0 | 0 | 0 | required for 1 |

* Bandit was confirmed to scan the saved code (66 and 116 LOC in two samples) and to flag B602/B324 on a known-bad sample.
* Zero findings do **not** establish that a CWE is absent. Bandit cannot see logic flaws such as open redirects (CWE-020) or path traversal through `os.path.join` misuse (CWE-022).

### Custom repo tasks
These were not re-scored: no independent tests exist. Treat their 8/10 as self-verified only.

## 7. Prompt leak: official tests inside the HumanEval prompts (found 2026-12-26)

**Finding.** Every HumanEval prompt in the historical suite files contains the official test suite:

| Suite file | HumanEval prompts | Prompts containing `def check(candidate)` |
|---|---|---|
| `benchmarks/humaneval_full.jsonl` | 164 | **164** |
| `benchmarks/combined_research_30.jsonl` | 10 | **10** |
| `benchmarks/mini_sec_humaneval.jsonl` | 2 | 0 (paraphrased prompts) |

Each leaky prompt reads: implement the function, then *"In `test_module.py`, import … and run the following
official OpenAI HumanEval ground-truth test suite"*, followed by the full official `check()` body
(e.g. `head -c 1500 benchmarks/humaneval_full.jsonl`). The pipeline then verified generated code against those
same tests. Count command:
`python3 -c "import json;L=[json.loads(l) for l in open('benchmarks/humaneval_full.jsonl')];print(sum('def check(candidate)' in x['prompt'] for x in L))"` → `164`.

**Consequences.**
* The combined30 HumanEval result (10/10) and any full-HumanEval run made from `humaneval_full.jsonl` are
  **contaminated**: the model saw the grading tests. Verdict: **NEEDS RE-RUN** with leak-free prompts.
* The mini-run HumanEval/0 result (1 graded, PASS) used a paraphrased prompt with no tests and is not affected,
  but n = 1 supports no rate.
* Hydrameda's agreement with the official verdict on those 10 tasks says little about false accepts: Hydrameda's
  own pytest run *was* the official test.

**Fix.** `evaluation/bench_run.py` (see `docs/EXPERIMENT_PROTOCOL.md`) gives the model only the official
`prompt` (signature + docstring) and `entry_point`. Official tests run only after Hydrameda's verdict is final.
`tests/test_bench_runner.py::test_end_to_end_structured_verdicts_and_no_leakage` inspects every prompt sent to a
fake model and fails if any official test line, the canonical solution, `METADATA`, or an earlier task's output
appears (mutation-checked: appending the official test to the prompt makes it fail).
The legacy `evaluate_benchmark.py` is marked as not for reported results.

