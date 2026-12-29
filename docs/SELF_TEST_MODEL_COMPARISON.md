# Self-test: three models side by side

Can a coding model's own tests tell its correct solutions from its wrong ones? And does agreement between
*other* models judge a solution better? This page puts the three models side by side. **Data from
different models are never pooled.** Protocol: `docs/SELF_TEST_PROTOCOL.md` (Amendments 2–5).

| | 3B | Qwen 7B | DeepSeek |
|---|---|---|---|
| Model | `qwen2.5-coder:3b` | `qwen2.5-coder:7b` | `deepseek-coder:6.7b-instruct-q4_K_M` |
| Rounds | **1** (Amendment 1) | **2** | **1** (Amendment 5: stopped for time) |
| Solutions scored | 163 | 326 | 163 |
| Data | `run1-round1` | `qwen7b-run1` | `deepseek-run1` |

Same 163 HumanEval problems, prompts, temperature 0.7, limits, frozen parser (`61a7d07`) and scoring for
all three. The 3B 90%-vs-100% and secondary figures are exploratory (planned only for the two new models).

Ground truth: HumanEval+ (primary). Intervals: 95%, bootstrap by problem (10,000 resamples, seed
20261227). A rate is given only when its denominator has at least 30 solutions from at least 20 problems;
otherwise counts only. "Wrong accepted" = share of officially wrong solutions that the test accepted;
"correct rejected" = share of officially correct solutions that it rejected.

## 1. Own tests, 100% pass mark (primary)

| | 3B | Qwen 7B | DeepSeek |
|---|---|---|---|
| A, wrong accepted | 5/35 = 14.3% (3.2–27.0) | 5/58 = 8.6% (1.6–18.2) | 5/53 = 9.4% (2.0–18.2) |
| A, correct rejected | 89/127 = 70.1% (62.0–77.9) | 145/267 = 54.3% (46.8–61.7) | 86/109 = 78.9% (70.8–86.2) |
| B, wrong accepted | 3/35 = 8.6% (0–19.2) | 6/58 = 10.3% (1.6–21.4) | 4/53 = 7.5% (1.7–15.4) |
| B, correct rejected | 84/128 = 65.6% (57.1–73.7) | 142/266 = 53.4% (46.0–60.9) | 81/109 = 74.3% (65.7–82.3) |
| B − A, wrong accepted (paired) | −5.7 pts (−17.5 to +5.1) | +1.7 pts (−4.2 to +7.8) | −1.9 pts (−10.5 to +6.2) |

All three models' own tests accept few wrong solutions but reject most correct ones. DeepSeek's tests
reject the most correct code.

## 2. Tests B: 90% vs 100% pass mark (planned for Qwen 7B and DeepSeek)

| | 3B (exploratory) | Qwen 7B | DeepSeek |
|---|---|---|---|
| Wrong accepted at 90% | 4/35 = 11.4% | 14/58 = 24.1% (11.7–37.8) | 10/53 = 18.9% (8.9–30.4) |
| Correct rejected at 90% | 63/128 = 49.2% | 108/266 = 40.6% (33.0–48.3) | 68/109 = 62.4% (53.1–71.4) |
| Paired 90 − 100, wrong accepted | +2.9 pts (0 to +8.6) | +13.8 pts (+5.1 to +24.1) | +11.3 pts (+3.8 to +20.8) |
| Paired 90 − 100, correct rejected | −16.4 pts (−22.7 to −10.2) | −12.8 pts (−17.1 to −8.8) | −11.9 pts (−18.4 to −6.4) |

For both planned models, the 90% mark is a real trade-off: it rescues about 12–13 points of correct code
and lets in about 11–14 points more wrong code. The cheap trade seen on 3B did not hold.

## 3. Secondary: the tests themselves

| | 3B | Qwen 7B | DeepSeek |
|---|---|---|---|
| Wrong asserts, A | 372/1570 = 23.7% | 544/3221 = 16.9% | 487/1603 = 30.4% |
| Wrong asserts, B | 374/1576 = 23.7% | 566/3228 = 17.5% | 494/1602 = 30.8% |
| Broken suites, A | 111/162 = 68.5% | 190/325 = 58.5% | 124/162 = 76.5% |
| Broken suites, B | 111/163 = 68.1% | 193/324 = 59.6% | 124/162 = 76.5% |
| Filtered suites, wrong accepted A / B | 11/35, 10/35 | 19/58, 19/58 | 16/53, 16/53 |
| Filtered suites, correct rejected A / B | 3/127, 3/128 | 2/267, 2/266 | 1/109, 1/109 |

A wrong assert fails the official solution when run alone; a broken suite has at least one. Filtered
suites drop wrong asserts using the official answer, so they are **not a usable method**. They show that
most correct-code rejections come from wrong asserts, and that removing them lets about a third of wrong
solutions through.

## 4. Cross-model judging (Amendments 4 and 4a)

Each model is judged only by the other two: inputs from their saved asserts (expected values ignored), an
input kept only when both judges run on it and every judge solution agrees. ACCEPT if the judged solution
matches on all kept inputs (at least 3), otherwise REJECT; fewer than 3 kept inputs is NOT SURE. Official
tests are used only to score the method. Shown below against each model's own tests, on the same
solutions.

| | 3B (judged by Qwen 7B + DeepSeek) | Qwen 7B (judged by 3B + DeepSeek) | DeepSeek (judged by 3B + Qwen 7B) |
|---|---|---|---|
| Cross-model, wrong accepted | 18/32 = 56.3% (38.7–73.3) | 29/51 = 56.9% (40.5–72.9) | 15/50 = 30.0% (17.6–43.1) |
| Cross-model, correct rejected | 6/123 = 4.9% (1.6–9.0) | 11/257 = 4.3% (1.2–8.0) | 3/107 = 2.8% (0–6.4) |
| NOT SURE, wrong / correct | 3 / 5 | 7 / 11 | 3 / 3 |
| Wrong accepted, NOT SURE counted as not accepted | 18/35 = 51.4% | 29/58 = 50.0% | 15/53 = 28.3% |
| Own tests A: wrong accepted / correct rejected | 14.3% / 70.1% | 8.6% / 54.3% | 9.4% / 78.9% |
| Own tests B: wrong accepted / correct rejected | 8.6% / 65.6% | 10.3% / 53.4% | 7.5% / 74.3% |
| Paired, accepted share, cross − A, correct code | +64.8 pts (55.7–73.8) | +51.6 pts (43.3–59.8) | +75.5 pts (66.0–84.0) |
| Paired, accepted share, cross − A, wrong code | +40.6 pts (18.8–62.5) | +47.1 pts (29.4–63.5) | +20.0 pts (4.0–36.0) |
| Paired, accepted share, cross − B, correct code | +61.8 pts (52.9–70.7) | +49.8 pts (41.0–58.3) | +72.6 pts (64.2–81.1) |
| Paired, accepted share, cross − B, wrong code | +46.9 pts (31.3–65.6) | +45.1 pts (25.0–63.0) | +22.0 pts (8.0–36.0) |

**Result: neither method is better on both counts.** Cross-model agreement rejects far less correct code
(3–5% against 53–79%) but accepts far more wrong code (30–57% against 8–14%). Every paired difference
excludes zero. Rounding floats to 9 places (sensitivity) changes only DeepSeek's correct rejected: 3 to 2 on
HumanEval+, 8 to 7 on HumanEval.

**How often the judges agreed on a wrong answer** (kept inputs where the agreed value differs from the
official solution's output):

| Judged model | Judges | Kept inputs | Agreed on a wrong value | Wrong solutions accepted resting on one | Correct solutions rejected only because of one |
|---|---|---|---|---|---|
| 3B | Qwen 7B + DeepSeek | 4,202 | 115 (2.7%) | 5 | 5 |
| Qwen 7B | 3B + DeepSeek | 6,628 | 156 (2.4%) | 9 | 9 |
| DeepSeek | 3B + Qwen 7B | 4,274 | 72 (1.7%) | 4 | 1 |

Inputs outside the official solution's domain (it raised or timed out): 10, 18 and 5, reported apart.
Most cross-model wrong accepts (13 of 18, 20 of 29 and 11 of 15) rest on no wrong agreed value: on every
kept input the agreed value matched the official output, so the kept inputs missed the bug.

Kept inputs per solution: median 27 (3B), 22 (Qwen 7B), 27 (DeepSeek). Infrastructure: 815 sandbox
records, 1 `WRONG_INTERFACE` note (Qwen 7B), no other errors. The first run saved every record, then
failed writing the bookkeeping file `inputs.json`; the rerun reused the saved records (`c896d3b`).

## 5. Exploratory: 3B vs Qwen 7B, correct code rejected, paired by problem

Defined in Amendment 5 after the unpaired rates were known. Problems where both models have at least one
officially correct solution with a verdict; Qwen 7B averaged over its two rounds.

| Test | Problems | 3B | Qwen 7B | Qwen 7B − 3B |
|---|---|---|---|---|
| A | 121 | 69.4% | 52.9% | −16.5 pts (−25.2 to −8.3) |
| B | 122 | 64.8% | 52.1% | −12.7 pts (−21.7 to −3.7) |
| A, Qwen 7B round 1 only | 115 | 68.7% | 50.4% | −18.3 pts (−27.8 to −8.7) |
| B, Qwen 7B round 1 only | 116 | 66.4% | 49.1% | −17.2 pts (−27.6 to −6.9) |

## 6. Granite, added late (Amendment 6)

`granite4.1:3b`, digest `6fd349357287…f303eb`, Q4_K_M, 3.4B parameters, IBM Granite family. **Added after
all other results above were seen**, to test a fourth family. One round, same 163 problems, prompts,
options, seed rule and scoring. **Never pooled** with the other models, and **not part of the cross-model
test**, which stays at three models. Reported as it came out.

Run: 489 of 489 calls, 0 errors, 0 cut off, 0 heat pauses over 20 minutes; integrity check passed before
any rate was computed. Toy check: 15 of 15 replies parsed, 100 of 100 asserts kept, about 15 s per call.
Solutions: 120 correct and 43 wrong (HumanEval+).

| Granite, HumanEval+ | A | B |
|---|---|---|
| Wrong accepted, 100% mark | 2/43 = 4.7% (0–11.8) | 4/43 = 9.3% (2.1–18.8) |
| Correct rejected, 100% mark | 74/118 = 62.7% (54.0–71.2) | 69/119 = 58.0% (49.2–66.7) |
| Wrong accepted, 90% mark | | 7/43 = 16.3% (5.7–28.2) |
| Correct rejected, 90% mark | | 49/119 = 41.2% (32.5–50.0) |
| Paired 90 − 100, wrong accepted | | +7.0 pts (0 to +16.3) |
| Paired 90 − 100, correct rejected | | −16.8 pts (−23.5 to −10.1) |
| B − A, wrong accepted (paired) | +4.7 pts (−4.2 to +14.3) | |
| Wrong asserts | 342/1601 = 21.4% | 313/1603 = 19.5% |
| Broken suites | 110/161 = 68.3% | 103/162 = 63.6% |
| Filtered suites, wrong accepted / correct rejected | 12/43, 3/118 | 14/43, 5/119 |

Granite fits the same pattern: its own tests accept few wrong solutions and reject most correct ones. It
lies between Qwen 7B and 3B on correct code rejected. Only 43 wrong solutions, so wrong-accept intervals are
wide. Data: `granite-run1`, `granite-run1-asserts`, `analysis-2026-12-29/granite_*.json`.

## Limitations

* **Rounds differ:** 3B 1, Qwen 7B 2, DeepSeek 1. DeepSeek stopped after round 1 for time (Amendment 5),
  decided before any of its rates were seen. Qwen 7B's figures cover more solutions than the others'.
* **Model age:** DeepSeek-Coder 6.7B is older than Qwen2.5-Coder, so differences may reflect model
  generation as well as model family or size.
* **Shared family:** 3B and Qwen 7B are both Qwen2.5-Coder. When DeepSeek is judged, both judges are Qwen
  models, whose mistakes may be correlated. When 3B or Qwen 7B is judged, one judge shares its family.
* **Post-hoc design:** the cross-model method was designed after the 3B and Qwen 7B own-test rates were
  known (Amendment 4). The DeepSeek and cross-model figures were not seen before the method was committed.
* **Small numbers of wrong solutions:** 35, 58 and 53 officially wrong solutions; wrong-accept intervals
  are wide.
* **Granite was added late**, after every other result here was known, and has one round. Its model
  card reports HumanEval scores, so the problems may be in its training data.
* One laptop, CPU only, temperature 0.7, HumanEval only. Results may not transfer to other tasks.

All results are reported as they came out. Data: `benchmarks/self_test/` (`deepseek-run1`,
`deepseek-run1-asserts`, `crossmodel-2026-12-29`, `analysis-2026-12-29`).
