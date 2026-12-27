# Self-test acceptance experiment: results (round 1)

Protocol: [SELF_TEST_PROTOCOL.md](SELF_TEST_PROTOCOL.md), frozen at `8dd8917`; code frozen at `1c916e9`;
Amendment 1 (`8a1d68e`) makes round 1 the final dataset for this report. The reason was time, and it was
decided before any rate had been seen. Data: [benchmarks/self_test/run1-round1/](../benchmarks/self_test/run1-round1/).
Every number below can be rebuilt with `evaluation/self_test/report.py` (see "Reproducing").

## Summary in plain English

We asked a small local model (qwen2.5-coder 3B) to solve 163 HumanEval problems. It also wrote its own
tests, once without seeing its solution (tests A) and once with it (tests B). The question was how often
those tests pass code that is actually wrong.

* By the stricter official tests (HumanEval+), **35 of 163 solutions were wrong**.
* The model's own tests passed **5 of those 35 (tests A)** and **3 of 35 (tests B)**. These are about 14% and
  9%, and the 95% intervals are wide: roughly 3–27% and 0–19%.
* **That low figure does not mean the tests are good.** Most of the suites are themselves wrong:
  * The figure holds for each set separately; the counts happen to match. In tests A, 110 of the 162
    scored suites fail the official reference solution and 1 more times it out. In tests B, 110 of 163
    fail and 1 times out.
  * As a result, the tests rejected **89 of 127 correct solutions (A)** and **84 of 128 (B)**.
  * Only 8 (A) and 6 (B) of the 35 wrong solutions were rejected by a suite that passes the reference
    solution. The other rejections (22 in A, 26 in B) came from suites that also fail the reference. But
    most of those wrong solutions also failed at least one *correct* assert in the same suite: 16 of 22
    (A) and 19 of 26 (B), in a later exploratory analysis (SELF_TEST_REPORT.md). So the broken suites
    often did detect the bug as well.
* Showing the model its own solution (B) changed little. B accepted 3 wrong solutions against A's 5, but
  the paired interval includes no difference.
* **As a gate, this model's self-tests mostly block everything.** When they do pass something, about 1 in
  9 (A) or 1 in 16 (B) of the passed solutions is wrong.

## Data integrity (checked before any rate was calculated)

`report.py integrity benchmarks/self_test/run1-round1`:

| Check | Result |
|---|---|
| Calls saved / expected | 489 / 489; none missing, unexpected or duplicated |
| Seeds, options, prompt version, model, prompts rebuilt from inputs | all 489 match; 0 mismatches |
| Request timeout | 1,800 s (`evaluation/self_test/ollama_client.py:21`). Longest call 170 s; **0 timeouts** |
| Infrastructure errors (log) | 0 in generation and 0 in scoring (976 scoring jobs; 0 sandbox errors, 0 missing records) |
| `done_reason` | `stop` for all 489; **0 cut-off outputs** |
| Solution model failures (cut off or syntax error) | 0 |

Parser drops, under the frozen single-line rule:

| | Tests A | Tests B |
|---|---|---|
| asserts kept | 1,570 | 1,576 |
| asserts dropped as invalid | 18: 6 multi-line or syntax, 10 using another name, 2 using `**` | 12: 11 multi-line or syntax, 1 using another name |
| valid asserts dropped beyond the 10-assert limit | 3 | 0 |
| asserts outside the parsed code block | 0 | 0 |
| suites left with no valid assert (NO_VERDICT) | 1 (HumanEval/50) | 0 |

The drops are concentrated in a few problems:
* HumanEval/113 and /87: asserts wrapped over several lines.
* HumanEval/50: every assert calls the helper `encode_shift`, which the whitelist does not allow.
* HumanEval/59: uses `2**10`.
* HumanEval/20: compares the result to `ValueError`.

**Reruns: none.** The timeout was long enough, no call timed out, and there were no infrastructure errors.
So nothing was changed or rerun, as Amendment 1 and the user's instruction require. No rerun entry is
needed in the protocol.

Run facts:
* Generation took 10,533 s and scoring 153 s, with 4 parallel requests and 8 threads.
* The heat guard paused work 26 times (49 log lines, one per waiting worker), at 90 °C or above.
* Token counts: 142,256 prompt tokens and 95,197 output tokens.

## Solutions by ground truth

| | HumanEval+ (primary) | HumanEval (secondary) |
|---|---|---|
| correct (PASS) | 128 | 133 |
| wrong (FAIL / TIMEOUT / WRONG_INTERFACE) | 35 | 30 |
| model failures (excluded) | 0 | 0 |

The two ground truths disagree on 7 problems. On 6, HumanEval+ is stricter:
* /22, /49, /86, /97 and /154 fail HumanEval+;
* /25 times out on it, because its trial-division loop is slow on large inputs.

The seventh, HumanEval/95, passes HumanEval+ but fails the original HumanEval with an `AttributeError`.
I did not investigate why. It is counted as correct under the primary ground truth and wrong under the
secondary one.

## Test verdicts

Primary ground truth (HumanEval+):

| | Tests A: ACCEPT | REJECT | NO_VERDICT | Tests B: ACCEPT | REJECT | NO_VERDICT |
|---|---|---|---|---|---|---|
| wrong solutions (35) | **5** | 30 | 0 | **3** | 32 | 0 |
| correct solutions (128) | 38 | 89 | 1 | 44 | 84 | 0 |

Secondary ground truth (HumanEval):

| | Tests A: ACCEPT | REJECT | NO_VERDICT | Tests B: ACCEPT | REJECT | NO_VERDICT |
|---|---|---|---|---|---|---|
| wrong solutions (30) | 3 | 27 | 0 | 1 | 29 | 0 |
| correct solutions (133) | 40 | 92 | 1 | 46 | 87 | 0 |

Suite validity: each suite was also run against the official canonical solution.

| | passes canonical | fails canonical | canonical times out | not run (NO_VERDICT) |
|---|---|---|---|---|
| Tests A | 51 | 110 | 1 | 1 |
| Tests B | 52 | 110 | 1 | 0 |

## Rates

**Reporting gate** (protocol §8): at least 30 wrong solutions with a verdict, from at least 20 problems.
* HumanEval+: 35 wrong solutions from 35 problems, all with a verdict from both A and B. **Passed.**
* HumanEval: exactly 30 from 30 problems. **Passed at the limit.**
* The false-reject and accepted-share denominators (127–133 and 43–47 solutions) also pass.

Intervals are 95% cluster-bootstrap intervals over problems (10,000 resamples, seed 20261227). With one
round, each problem is one unit.

| Metric | HumanEval+ A | HumanEval+ B | HumanEval A | HumanEval B |
|---|---|---|---|---|
| **Wrong-accept rate** (primary): wrong ACCEPT / (ACCEPT + REJECT) | **5/35 = 14.3%** [3.2, 27.0] | **3/35 = 8.6%** [0.0, 19.2] | 3/30 = 10.0% [0.0, 22.2] | 1/30 = 3.3% [0.0, 11.1] |
| same, NO_VERDICT in the denominator | 5/35 = 14.3% [3.2, 27.0] | 3/35 = 8.6% [0.0, 19.2] | 3/30 = 10.0% [0.0, 22.2] | 1/30 = 3.3% [0.0, 11.1] |
| False-reject rate: correct REJECT / (ACCEPT + REJECT) | 89/127 = 70.1% [62.0, 77.9] | 84/128 = 65.6% [57.1, 73.7] | 92/132 = 69.7% [61.8, 77.4] | 87/133 = 65.4% [57.1, 73.5] |
| Share of accepted solutions that are wrong | 5/43 = 11.6% [2.6, 22.0] | 3/47 = 6.4% [0.0, 14.3] | 3/43 = 7.0% [0.0, 15.6] | 1/47 = 2.1% [0.0, 7.1] |

No wrong solution got a NO_VERDICT, so the two wrong-accept rows are identical.

### Wrong accepts split by suite validity

| | HumanEval+ A | HumanEval+ B | HumanEval A | HumanEval B |
|---|---|---|---|---|
| tests valid, missed the bug | 4 | 3 | 2 | 1 |
| tests themselves wrong | 1 | 0 | 1 | 0 |

### A vs B on the same wrong solutions (paired)

| | HumanEval+ (n = 35) | HumanEval (n = 30) |
|---|---|---|
| both accept | 2 | 1 |
| both reject | 29 | 27 |
| only A accepts | 3 | 2 |
| only B accepts | 1 | 0 |
| difference, B rate − A rate | −5.7 points [−17.5, +5.1] | −6.7 points [−17.1, 0.0] |

B accepted fewer wrong solutions than A. The discordant pairs number only 4 and 2, and both intervals
reach 0, so **this round shows no clear effect** of letting the model see its own solution.

### Descriptive breakdown (not pre-registered)

These counts come from `report.py breakdown`. They were not in the protocol and get no rates or
intervals. They show why the wrong-accept rate is low.

| HumanEval+ | wrong, ACCEPT | wrong, REJECT | correct, ACCEPT | correct, REJECT |
|---|---|---|---|---|
| A, suite passes canonical | 4 | **8** | 38 | 1 |
| A, suite fails canonical | 1 | **22** | 0 | 88 |
| B, suite passes canonical | 3 | **6** | 43 | 0 |
| B, suite fails canonical | 0 | **26** | 1 | 84 |

* 22 of the 30 wrong solutions rejected by A, and 26 of the 32 rejected by B, were rejected by suites that
  would also reject the correct reference solution.
* That does not mean those suites missed the bug. Running each assert alone (exploratory, see
  SELF_TEST_REPORT.md) shows that 16 of the 22 (A) and 19 of the 26 (B) also fail at least one assert that
  the reference passes. Only 6 (A) and 7 (B) were rejected solely by wrong asserts.
* Among wrong solutions whose suite passes the reference, A accepted 4 and rejected 8, and B accepted 3 and
  rejected 6.
* These are small counts, below the reporting gate, so they are counts only.

## Five example wrong accepts (HumanEval+ ground truth)

The causes come from reading the saved solution, the suite and the official reference solution. The
scorer reports only that an official assertion failed or timed out, not which input failed. None of this
generated code was run outside the sandbox.

1. **HumanEval/25 `factorize`** (accepted by A and B; HumanEval+ TIMEOUT; HumanEval PASS).
   * The solution tries every divisor up to n instead of stopping at √n, so it is far too slow on large
     inputs and timed out on the HumanEval+ input set (10 s).
   * Both suites test only small numbers (up to 125). Tests valid, **missed the bug** (performance).
2. **HumanEval/74 `total_match`** (A and B; fails both official suites).
   * The task says to return the first list when the two totals are equal. The solution uses `<` and
     returns the second list on a tie.
   * Neither suite has a tie with different lists; the only tie, `([], [])`, gives `[]` either way. Tests
     valid, **missed the bug** (edge case).
3. **HumanEval/103 `rounded_avg`** (A; fails both).
   * The solution floors the average (`//`) instead of rounding it.
   * Every test case has either a whole-number average or a half that rounds down, such as (20, 33) with
     average 26.5, which Python rounds to 26. Tests valid, **missed the bug**.
4. **HumanEval/125 `split_words`** (A; fails both).
   * The solution counts letters at even alphabet positions (a, c, e) instead of odd ones (b, d, f).
   * Its test `split_words("abcde") == 3` has the same mistake; the right answer is 2 (b and d). The suite
     fails the reference solution: **tests themselves wrong**, sharing the bug.
5. **HumanEval/154 `cycpattern_check`** (B; HumanEval+ FAIL; HumanEval PASS).
   * The solution checks each rotation of `b` with `find`. For an empty `b` there are no rotations, so it
     returns `False`, while the reference returns `True`.
   * This is the likely failing input in HumanEval+, inferred from the code; the scorer does not say which
     input failed. The suite has no empty-string case. Tests valid, **missed the bug** (edge case).

The other wrong accepts are /49 `modp` (A), whose failing HumanEval+ input could not be found by
inspection, and /25 and /74, already counted above under B.

## Limitations

* **One round.** Each problem contributes one sample at temperature 0.7, so a different seed could flip
  individual verdicts. Rounds 2 and 3, if run later, will be reported separately whatever they show
  (Amendment 1).
* **One small model.** This is qwen2.5-coder 3B, Q4_K_M, with a 4,096-token context. Its tests are mostly
  wrong (110 suites in A and 110 in B fail the reference), so many rejections come from suites that would also reject
  correct code. Many of those suites also contain correct asserts that the wrong code fails
  (SELF_TEST_REPORT.md, section 3.3). A stronger model would write more valid tests, and its wrong-accept rate could be
  higher or lower.
* **The model may have seen HumanEval in training.** That could inflate both the solution pass rate and the
  quality of its tests.
* **Ground truth depends on the official test suites.** HumanEval+ is stricter but not complete, and on one
  problem (/95) the two suites disagree in the "wrong" direction.
* **The parser's rules affect the outcome.** Only single-line asserts that call the target function are
  kept, so multi-line asserts and helper calls are dropped. This made 1 suite NO_VERDICT and removed
  33 asserts in total.
* **This does not measure the Hydrameda pipeline.** It has no planner, repair loop, VerificationPipeline,
  approval gate or consolidation. It measures only how well one model's own tests act as an acceptance
  check for its own code.
* **The intervals are wide** with 30–35 wrong solutions. "About 14%" could plausibly be anything from about
  3% to 27%.

## Clarification (added later)

* "110 of 163" was ambiguous. It is 110 in **each** set: 110 of the 162 scored tests-A suites (1 had
  no verdict), and 110 of 163 tests-B suites. One more suite in each set times out on the reference. No
  number changed.
* A follow-up per-assert analysis and audit are in [SELF_TEST_REPORT.md](SELF_TEST_REPORT.md). It found
  that on some inputs the original HumanEval reference solution disagrees with the HumanEval+ one: /124
  is a reference bug, and most of the others are out-of-spec inputs. Judged by the HumanEval+ reference,
  5 suites (2 in A, 3 in B) would pass instead of fail. An earlier version of this note said 6 (3 and 3).
  That count was based only on the failing asserts; /22 A still fails because two of its asserts that pass
  the original reference fail the HumanEval+ one. The pre-registered results above use the original
  reference, as the protocol specifies, and are unchanged.

## Reproducing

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
.venv/bin/python evaluation/self_test/report.py examples benchmarks/self_test/run1-round1 8
```

These need the official HumanEval file at `benchmarks/official/humaneval/HumanEval.jsonl.gz`, which is
pinned by SHA-256, to look up entry points. They run no model calls and no sandbox.
