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

Exploratory analyses, done after the data was seen, add detail:
* About 24% of all asserts are wrong (372 of 1,570 in A, 374 of 1,576 in B). Only 51 (A) and 52 (B) suites
  are free of wrong asserts.
* Most wrong solutions rejected by broken suites also fail at least one correct assert in the same suite:
  16 of 22 (A) and 19 of 26 (B).
* Removing the wrong asserts, which needs the official answer and so is not a usable method, cuts the
  rejection of correct code to 3 in each set, but raises wrong accepts to 11 (A) and 10 (B) of 35.

The data shows no difference between A and B. The study is one round, of one small model, on a public
benchmark.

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
produced in the sandbox. **The labels come from one AI annotator (the coding assistant that ran this
analysis) and have not yet been checked by a person.** A blank sheet for independent human labelling is in
`benchmarks/self_test/run1-round1-asserts/labelling_sheet.csv`, with its guide in
[SELF_TEST_LABELLING_GUIDE.md](SELF_TEST_LABELLING_GUIDE.md).

**28 of the 30 cases are errors in the model's tests. The other 2 are errors in the reference solution:**
the /124 asserts in A and B, which are correct per the problem text.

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
* Judged by the HumanEval+ reference, applied to *all* asserts (section 3.3), **5 suites** would pass
  instead of fail: /97 A and B, /132 A and B, and /76 B. An earlier version said 6, including /22 A, but
  that count looked only at failing asserts. /22 A contradicts itself on whether booleans count as
  integers, so it fails under either reference.
* The pre-registered analysis uses the original reference, as specified, and is unchanged.

### 3.3 Further exploratory analyses (added after section 3.2; not pre-registered)

All of these use HumanEval+ as ground truth unless stated, and are counts only. Each saved assert was also
run on its own against **the model's own solution**, in the same sandbox:
* A: 1,145 pass and 425 fail.
* B: 1,152 pass and 424 fail.

As a check, recombining those per-assert results reproduces every suite-level verdict, with 0
mismatches.

**Filtered suites: an oracle, not a method.** Each suite was reduced to the asserts that pass the
reference solution, and every solution was scored again. **This uses the official answer to decide which
asserts to keep, so it shows what the model's tests could do at best. It is not a method anyone could use
without that answer.**

| Filtered suites | wrong: ACCEPT | wrong: REJECT | wrong: no asserts left | correct: ACCEPT | correct: REJECT | correct: no asserts left |
|---|---|---|---|---|---|---|
| Tests A | 11 | 24 | 0 | 123 | 3 | 1 |
| Tests B | 10 | 25 | 0 | 124 | 3 | 1 |
| *Unfiltered, for comparison: A* | *5* | *30* | | *38* | *89* | *1 (NO_VERDICT)* |
| *Unfiltered, for comparison: B* | *3* | *32* | | *44* | *84* | |

* Filtering removes almost all rejection of correct code, but about doubles the acceptance of wrong code.
* The 3 correct solutions still rejected in each set are:
  * HumanEval/95, which has a real crash that HumanEval+ misses;
  * HumanEval/44, which raises on base 10, outside the problem's "base numbers are less than 10";
  * HumanEval/140, which differs from the reference on trailing double spaces, an input the official
    tests don't cover.

**Wrong solutions rejected by suites that fail the reference:**

| | rejected by a suite that fails the reference | also fail at least one correct assert | fail only wrong asserts |
|---|---|---|---|
| Tests A | 22 | **16** | 6 |
| Tests B | 26 | **19** | 7 |

**Pass-fraction thresholds.** A suite accepts when at least the given share of its asserts (all of them,
unfiltered) pass on the solution. 100% is the pre-registered rule. **No threshold is picked as best**:
any choice would be made on this same data.

| Threshold | A: wrong accepted (of 35) | A: correct rejected (of 127) | B: wrong accepted (of 35) | B: correct rejected (of 128) |
|---|---|---|---|---|
| ≥ 50% | 27 | 17 | 24 | 15 |
| ≥ 70% | 20 | 38 | 18 | 36 |
| ≥ 80% | 16 | 52 | 12 | 50 |
| ≥ 90% | 10 | 69 | 4 | 63 |
| 100% | 5 | 89 | 3 | 84 |

**Sensitivity.** The main result is compared with three variations, each with 95% intervals where the
measure is a pre-registered rate:
* /95 counted as wrong: it crashes on the original HumanEval;
* /25 excluded: its only failure is a HumanEval+ timeout;
* assert validity judged by the HumanEval+ reference, with all asserts re-run.

| Variation | wrong solutions | wrong accept A | wrong accept B | false reject A | false reject B | valid suites A / B | wrong accepts A: missed bug / tests wrong | filtered: wrong accepted A / B | filtered: correct rejected A / B |
|---|---|---|---|---|---|---|---|---|---|
| main | 35 | 5/35, 14.3% (3.2–27.0) | 3/35, 8.6% (0.0–19.2) | 89/127, 70.1% (62.0–77.9) | 84/128, 65.6% (57.1–73.7) | 51 / 52 | 4 / 1 | 11 / 10 | 3 / 3 |
| /95 counted as wrong | 36 | 5/36, 13.9% (3.1–26.5) | 3/36, 8.3% (0.0–18.8) | 88/126, 69.8% (61.8–77.7) | 83/127, 65.4% (56.8–73.6) | 51 / 52 | 4 / 1 | 11 / 10 | 2 / 2 |
| /25 excluded | 34 | 4/34, 11.8% (2.8–24.2) | 2/34, 5.9% (0.0–15.2) | 89/127, 70.1% (62.2–77.8) | 84/128, 65.6% (57.5–73.9) | 50 / 51 | 3 / 1 | 10 / 9 | 3 / 3 |
| validity by the HumanEval+ reference | 35 | unchanged | unchanged | unchanged | unchanged | 53 / 55 | 4 / 1 | 9 / 9 | 3 / 3 |

None of the variations changes the picture: high rejection of correct code, and low but uncertain
acceptance of wrong code. Assert validity doesn't enter the pre-registered rates, which is why the last
row leaves them unchanged.

**A correct solution accepted by a broken B suite (HumanEval/4).**
* The B suite's assert `mean_absolute_deviation([]) == 0.0` fails the reference, which raises
  `ZeroDivisionError` on an empty list. So does the HumanEval+ reference.
* The model's own solution starts with `if not numbers: return 0.0`, so its test and its solution make the
  same defensive choice for an input the problem doesn't define.
* Neither official suite tests an empty list, so the solution counts as correct, and the suite accepts it
  even though one of its asserts disagrees with the reference.

**How wrong asserts cluster.**
* **By problem:** 746 wrong asserts over 163 problems, counting A and B together.
  * 34 problems have none, 34 have 1–2, 38 have 3–5, 37 have 6–10, and 20 have 11 or more.
  * The 10% of problems with the most wrong asserts hold 30% of them, the top quarter holds 59%, and the
    top half holds 88%.
* **A and B break on the same problems.** Of the 162 problems where both suites have a verdict:
  * 93 have both suites broken, 34 have both valid, 18 have only A broken and 17 only B broken.
  * When A is broken, B is broken on 93 of 111 problems. When A is valid, B is broken on 17 of 51.
  * So the problem matters more than whether the model saw its solution.

## 4. Discussion

For this model, a self-written test suite works mainly as a **filter that rejects most code**, not as a
fine-grained check:
* About one assert in four is wrong. Most are wrong expected values from arithmetic or tracing mistakes,
  and some come from misreading the task.
* With up to 10 asserts per suite, most suites contain at least one wrong assert.
* So two thirds of correct solutions are rejected.

Part of the low wrong-accept rate follows from this: many rejections of wrong code come from suites that
would also reject correct code. But a broken suite isn't blind:
* most wrong solutions it rejected (16 of 22 in A, 19 of 26 in B) also fail one of its correct asserts;
* among the 51–52 suites that pass the reference, wrong solutions were accepted 4 of 12 times (A) and 3 of
  9 times (B).

These counts are too small to estimate a rate.

The filtered-suite and threshold analyses (section 3.3) show the trade-off directly. Every way of
loosening the rule lowers the rejection of correct code and raises the acceptance of wrong code. Neither
analysis was set before the data was seen, and filtering needs the official answer.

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
  * The two official references disagree on some inputs, which affects 5 suites' validity labels (section
    3.3, sensitivity).
* **The parser shapes the result.** Only single-line asserts calling the target function were kept: 33
  were dropped, and 1 suite ended up with NO_VERDICT.
* **The exploratory parts came after the data was seen.** The per-assert analysis, the validity breakdown
  and the audit were not pre-registered.
* **The audit labels need human checking.** They come from one AI annotator, and only the first wrong
  assert of each sampled suite was labelled.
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
.venv/bin/python evaluation/self_test/report.py exploratory benchmarks/self_test/run1-round1 benchmarks/self_test/run1-round1-asserts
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
.venv/bin/python evaluation/self_test/report.py asserts-recheck benchmarks/self_test/run1-round1 /tmp/asserts-new all
```
```bash
.venv/bin/python evaluation/self_test/report.py asserts-solution benchmarks/self_test/run1-round1 /tmp/asserts-new
```
```bash
.venv/bin/python evaluation/self_test/labelling.py sheet benchmarks/self_test/run1-round1 /tmp/asserts-new /tmp/labelling_sheet.csv
```
```bash
.venv/bin/python evaluation/self_test/report.py audit benchmarks/self_test/run1-round1 /tmp/asserts-new
```

The audit labels are in `benchmarks/self_test/run1-round1-asserts/audit_labels.json`, and the sample with
its sandbox probes is in `audit.json`. The original run (`run1-round1/`) is never modified.
