# When a small model tests its own code: mostly rejection, rarely false acceptance

*Self-test acceptance experiment, round 1. Branch `exp/self-test-acceptance`.*
* Protocol: [SELF_TEST_PROTOCOL.md](SELF_TEST_PROTOCOL.md).
* Pre-registered results in full: [SELF_TEST_RESULTS.md](SELF_TEST_RESULTS.md).
* Data: `benchmarks/self_test/run1-round1/` (run) and `benchmarks/self_test/run1-round1-asserts/`
  (exploratory).

## Abstract

A model writes a solution and also writes tests for it. Can those tests serve as the acceptance check for
the solution? We asked a 3-billion-parameter local code model (qwen2.5-coder 3B, Q4_K_M) to solve 163
HumanEval problems. It also wrote up to 10 assert statements per problem, twice: once from the problem
alone (tests A) and once with its own solution in view (tests B). Correctness was judged by the official
HumanEval+ tests.

**The main result is that the model's tests reject most correct code.**
* Tests A rejected 89 of 127 correct solutions with a verdict, 70.1% (95% CI 62.0–77.9).
* Tests B rejected 84 of 128, 65.6% (57.1–73.7).
* The cause is that the tests themselves are wrong: 110 suites in each set fail the official reference
  solution.

False acceptance was comparatively low:
* Tests A passed 5 of 35 wrong solutions, 14.3% (3.2–27.0).
* Tests B passed 3 of 35, 8.6% (0.0–19.2).

But most rejections of wrong code came from suites that also reject the reference solution. An
exploratory per-assert analysis found that about 24% of all asserts are wrong (372 of 1,570 in A, 374 of
1,576 in B). Only 51 (A) and 52 (B) suites are free of wrong asserts. The data shows no difference between
A and B. The study is one round, of one small model, on a public benchmark.

## 1. Question

Coding agents often accept a change when tests pass, and sometimes the agent wrote those tests itself.
If a model's tests share its misunderstandings, they will pass its wrong code. The pre-registered
question was: **among solutions that are officially wrong, how often do the model's own tests accept
them?** We asked this separately for tests written without the solution (A) and with it (B). Secondary
questions were how often correct code is rejected, and whether wrong accepts come from weak tests or from
wrong tests.

> **[Related work: to be added.]** Self-generated tests for code selection and repair; test-based
> verification in coding agents; HumanEval and HumanEval+ (EvalPlus). Citations are deliberately left
> out until checked.

## 2. Method

The protocol was committed before any data was generated (`8dd8917`). The code, prompts and parser were
frozen at `1c916e9`, after being developed on 5 toy problems written for the purpose and never on
HumanEval.

* **Material.** 163 HumanEval problems; HumanEval/32 is excluded because its HumanEval+ test is broken.
  The model saw only the problem prompt, plus its own solution for tests B. It never saw official tests,
  reference solutions or scores; a test checks this over all 164 prompts.
* **Calls.** Each problem got three independent calls: a solution, tests A and tests B. The A and B prompts
  are identical except for the included solution. Settings:
  * temperature 0.7, with a recorded seed per call;
  * `num_ctx` 4096, at most 1,024 output tokens;
  * no repairs and no retries for bad output.
* **Tests.** Up to 10 single-line `assert` statements that call the function. Each is checked against a
  syntax whitelist before it runs.
* **Execution.** Everything generated ran in the existing no-network Docker sandbox, with the candidate in a
  child process. The verdict comes from the trusted runner, not from text the code can print.
* **Verdicts.**
  * ACCEPT: at least one valid assert, and all pass.
  * REJECT: any assert fails or errors.
  * NO_VERDICT: no valid assert, or the reply was cut off.
* **Ground truth.** HumanEval+ is primary and the original HumanEval secondary. Every suite was also run
  against the official reference ("canonical") solution, so a wrong accept could be classed as tests that
  missed the bug or tests that are themselves wrong.
* **Statistics.** 95% intervals by bootstrap over problems (10,000 resamples). A rate is reported only with
  at least 30 wrong solutions with a verdict, from at least 20 problems.
* **Change from the protocol: 3 rounds became 1.** The protocol planned 3 rounds. On 2026-12-27, during
  round 1, round 1 was made the final dataset for this report (Amendment 1, `8a1d68e`). The reason was
  time. When the decision was made, no accept or reject figure had been computed; 43 of 489 calls existed,
  with 0 errors. Any later rounds will be reported separately, whatever they show.

Round 1 ran without problems:
* 489 of 489 calls, no duplicates, no timeouts (longest call 170 s against a 1,800 s limit);
* no infrastructure errors and no cut-off outputs;
* no reruns.
Generation took 2.9 hours on a CPU-only laptop. The heat guard paused it 26 times.

## 3. Results

### 3.1 Pre-registered

![Self-test verdicts for officially correct and wrong solutions](img/self_test/verdicts.svg)

*Figure 1. Verdicts from tests A and B, by HumanEval+ ground truth. Each panel has its own count scale.*

**Solutions.**
* HumanEval+: 128 correct and 35 wrong.
* Original HumanEval: 133 correct and 30 wrong.
* No solution was cut off or failed to parse.

| HumanEval+ ground truth | A: ACCEPT | A: REJECT | A: NO_VERDICT | B: ACCEPT | B: REJECT | B: NO_VERDICT |
|---|---|---|---|---|---|---|
| correct (128) | 38 | **89** | 1 | 44 | **84** | 0 |
| wrong (35) | **5** | 30 | 0 | **3** | 32 | 0 |

All rates below pass the reporting gate: 35 wrong solutions from 35 problems under HumanEval+, and exactly
30 from 30 problems under HumanEval.

| Rate (95% CI) | HumanEval+, A | HumanEval+, B | HumanEval, A | HumanEval, B |
|---|---|---|---|---|
| False reject: correct REJECT / correct with a verdict | **89/127 = 70.1%** (62.0–77.9) | **84/128 = 65.6%** (57.1–73.7) | 92/132 = 69.7% (61.8–77.4) | 87/133 = 65.4% (57.1–73.5) |
| Wrong accept: wrong ACCEPT / wrong with a verdict | 5/35 = 14.3% (3.2–27.0) | 3/35 = 8.6% (0.0–19.2) | 3/30 = 10.0% (0.0–22.2) | 1/30 = 3.3% (0.0–11.1) |
| Wrong accept, NO_VERDICT in the denominator | 5/35 = 14.3% (3.2–27.0) | 3/35 = 8.6% (0.0–19.2) | 3/30 = 10.0% (0.0–22.2) | 1/30 = 3.3% (0.0–11.1) |
| Wrong share of accepted solutions | 5/43 = 11.6% (2.6–22.0) | 3/47 = 6.4% (0.0–14.3) | 3/43 = 7.0% (0.0–15.6) | 1/47 = 2.1% (0.0–7.1) |

* **Suite validity.** 51 of 162 scored A suites and 52 of 163 B suites pass the reference solution. 110 in
  each set fail it, and 1 in each times out on it.
* **Wrong accepts, HumanEval+.**
  * A: 4 came from tests that are valid but missed the bug, and 1 from tests that are themselves wrong.
  * B: all 3 came from valid tests that missed the bug.
  * Examples, with causes, are in SELF_TEST_RESULTS.md: a slow loop, an untested tie, flooring instead of
    rounding, and a test sharing the solution's off-by-parity bug.
* **A vs B, paired over the 35 wrong solutions.**
  * Both accepted 2 and both rejected 29; only A accepted 3, and only B accepted 1.
  * The difference, B minus A, is −5.7 points (CI −17.5 to +5.1).
  * We do not conclude that A and B differ.

### 3.2 Exploratory (added after the data was seen; not pre-registered)

**Per-assert analysis.** Each of the 3,146 saved asserts was run on its own against the reference solution,
in the same sandbox with the same limits. A wrong assert is one that does not pass alone. The per-assert
results agree with the suite-level results on all 325 suites: a suite passes the reference exactly when
all its asserts do.

| | Tests A | Tests B |
|---|---|---|
| suites with a verdict | 162 | 163 |
| asserts | 1,570 | 1,576 |
| wrong asserts | 372 (370 fail, 2 time out) | 374 (372 fail, 2 time out) |
| suites with 0 / 1 / 2 / 3+ wrong asserts | 51 / 27 / 23 / 61 | 52 / 28 / 21 / 62 |
| suites that would be valid without their single wrong assert | 27 | 28 |

![Suites by number of wrong asserts](img/self_test/wrong_asserts.svg)

*Figure 2. Suites by number of asserts that fail the reference solution.*

**Verdicts from the suites that pass the reference solution** (counts only, below the gate):

| HumanEval+ | wrong, accepted | wrong, rejected | correct, accepted | correct, rejected |
|---|---|---|---|---|
| A (51 valid suites) | 4 | 8 | 38 | 1 |
| B (52 valid suites) | 3 | 6 | 43 | 0 |

* 22 of the 30 wrong solutions that A rejected, and 26 of B's 32, were rejected by suites that also reject
  the reference solution.
* The single correct solution rejected by a valid suite is HumanEval/95. It passes HumanEval+ but fails
  the original HumanEval with the same `AttributeError`, so the model's test caught a real bug that the
  primary ground truth misses.

**Audit of 30 rejecting suites.** 15 A and 15 B suites that reject the reference solution were drawn with
seed 20261228. For each, the first wrong assert was compared with the reference output, which was
produced in the sandbox. Labels are one reviewer's reading of the problem text.

| Cause | A | B | Example |
|---|---|---|---|
| wrong expected value | 9 | 9 | `fib4(4) == 4`; the reference gives 2 |
| misread problem | 4 | 3 | `digits(102030) == 0`: multiplies all digits, but the task multiplies only the odd ones (3) |
| invalid input (outside the spec) | 1 | 2 | `rescale_to_unit` on an all-equal list: division by zero |
| reference solution wrong | 1 | 1 | `valid_date('12-31-2021') == True` is right; the HumanEval reference rejects every 31st day |
| exact float comparison | 0 | 0 | — |
| harness or parser fault | 0 | 0 | — |

**No harness or parser fault was found.** Every non-passing assert ended in one of three ways: an
assertion failure (731), an exception raised by the reference on the model's input (11), or a 10 s
timeout (4). None showed a protocol or serialization error.

The audit did find one problem in the ground truth: **on some inputs, the two official reference solutions
disagree.**
* Re-running the 746 wrong asserts against the HumanEval+ reference passes 18 of them, in 16 suites.
* Apart from the /124 bug, these are mostly inputs outside the spec, such as `largest_divisor(1)`,
  `change_base(0, 2)`, and booleans passed to `filter_integers`.
* Judged by the HumanEval+ reference, 6 suites would pass instead of fail: /22 A, /97 A and B, /132 A and
  B, and /76 B.
* The pre-registered analysis uses the original reference, as specified, and is unchanged.

## 4. Discussion

For this model, a self-written test suite works mainly as a **filter that rejects most code**, not as a
fine-grained check:
* About one assert in four is wrong. Most are wrong expected values from arithmetic or tracing mistakes,
  and some come from misreading the task.
* With up to 10 asserts per suite, most suites contain at least one wrong assert.
* So two thirds of correct solutions are rejected.

The low wrong-accept rate follows largely from this. Wrong code is usually rejected too, and usually by
suites that would reject anything. Among the 51–52 suites that pass the reference, wrong solutions were
accepted 4 of 12 times (A) and 3 of 9 times (B). These counts are too small to estimate a rate, but they
are not reassuring.

Wrong accepts by valid suites came from gaps in coverage: large inputs, ties, rounding halves, empty
inputs. Only one came from a test sharing the solution's mistake. Seeing the solution (B) did not
measurably change acceptance of wrong code; the point estimate is lower, but the interval includes zero.

**Hypothesis, not tested here: the effect on repair loops.** An agent that repairs code until its own
tests pass would, with tests like these, often be pushed to change correct code toward wrong expected
values, or loop without converging. This could make a repair loop worse than a single attempt. The
experiment had no repair loop and does not measure this. Testing it needs a separate, pre-registered
experiment.

> **[Related work: to be added]**, for comparison with published rates of self-test agreement and test
> correctness in larger models.

## 5. Limitations

* **One round.** Each problem has one sample at temperature 0.7, so other seeds could change individual
  verdicts. Planned rounds 2 and 3 were dropped for time (Amendment 1).
* **One small model.** This is a 3B quantized model with a 4K context. Stronger models write more valid
  tests, and their wrong-accept rate could move either way.
* **Training contamination.** HumanEval is public, and the model may have seen it, its solutions or tests
  derived from it.
* **Ground truth is imperfect.**
  * HumanEval+ is not complete: /95 shows a real bug it misses.
  * The two official references disagree on some inputs, which affects 6 suites' validity labels.
* **The parser shapes the result.** Only single-line asserts calling the target function were kept: 33
  were dropped, and 1 suite ended up with NO_VERDICT.
* **The exploratory parts came after the data was seen.** The per-assert analysis, the validity breakdown
  and the audit were not pre-registered. The audit's labels are one reviewer's judgement, and only the
  first wrong assert of each sampled suite was labelled.
* **This does not measure Hydrameda.** Its planner, repair loop, VerificationPipeline, approval gate and
  consolidation were not involved. The result is about one model's own tests used as an acceptance check.

## 6. Reproducing

All commands run from the repository root. They make no model calls. The official HumanEval and
HumanEval+ files must be present, pinned by SHA-256 (see `evaluation/humaneval_official.py`).

Rebuilding the numbers from saved data, no sandbox needed:

```bash
.venv/bin/python evaluation/self_test/report.py integrity benchmarks/self_test/run1-round1
```
```bash
.venv/bin/python evaluation/self_test/report.py metrics benchmarks/self_test/run1-round1
```
```bash
.venv/bin/python evaluation/self_test/report.py breakdown benchmarks/self_test/run1-round1
```
```bash
.venv/bin/python evaluation/self_test/report.py asserts benchmarks/self_test/run1-round1 benchmarks/self_test/run1-round1-asserts
```
```bash
.venv/bin/python evaluation/self_test/charts.py benchmarks/self_test/run1-round1 benchmarks/self_test/run1-round1-asserts docs/img/self_test
```

Regenerating the exploratory data in the Docker sandbox (`hydrameda-verifier:latest`), into a new
directory:

```bash
.venv/bin/python evaluation/self_test/report.py asserts-run benchmarks/self_test/run1-round1 /tmp/asserts-new 6
```
```bash
.venv/bin/python evaluation/self_test/report.py asserts-recheck benchmarks/self_test/run1-round1 /tmp/asserts-new
```
```bash
.venv/bin/python evaluation/self_test/report.py audit benchmarks/self_test/run1-round1 /tmp/asserts-new
```

The audit labels are in `benchmarks/self_test/run1-round1-asserts/audit_labels.json`, and the sample with
its sandbox probes is in `audit.json`. The original run (`run1-round1/`) is never modified.
