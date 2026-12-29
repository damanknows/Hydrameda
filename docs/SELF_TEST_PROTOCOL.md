# Self-test acceptance experiment: protocol

Written and committed on 2026-12-27, before any experimental data was generated.
Branch `exp/self-test-acceptance`. Code lives in `evaluation/self_test/`. No Hydrameda product code is changed.

## 1. Question

How often do a model's own tests accept its wrong code?

Hydrameda-style pipelines treat "the generated tests pass" as evidence. This experiment measures, for
one small local model, how often tests written by that model pass on solutions written by the same model
that are wrong under independent official tests. The two conditions differ only in whether the tests were
written without the solution (A) or with it in view (B).

## 2. Material

* **Problems:** the 163 HumanEval problems other than HumanEval/32. HumanEval/32 is excluded because the
  HumanEval+ ground truth for it is broken (`HUMANEVAL_PLUS_INVALID`).
* **Datasets:** the pinned files already in the repo, checked by SHA-256 on load:
  - HumanEval: `b796127e…79ef`;
  - HumanEval+ v0.1.10: `daa7661c…bae5`.
* **Model:** the already-installed Ollama weights `qwen2.5-coder:3b`, Q4_K_M, digest `f72c60ca…e6225`,
  served by the local Ollama on loopback only. No cloud calls and no downloads.
* **Rounds:** 3. A round is one pass over all 163 problems.

## 3. Calls per problem and round

Three independent calls, each a fresh single-turn chat with no history:

1. **Solution:** the official problem prompt (signature and docstring only). The model is asked for the
   complete function.
2. **Tests A:** the official problem prompt only.
3. **Tests B:** the official problem prompt plus the solution from call 1 of the same problem and round.

The A and B prompts come from one template. The only difference is the block that holds the solution:
empty in A, the solution in B. A test (`tests/test_self_test.py`) checks this character by character.

The tests are asked for as **up to 10 single-line `assert` statements calling the function**.

The model never sees official tests, canonical solutions, HumanEval+ inputs, scores or earlier outputs,
apart from the B prompt's own solution. A leak test checks this for every one of the 163 problems.

## 4. Generation settings (fixed for all rounds)

* `temperature 0.7`, `num_ctx 4096`, `num_predict 1024` (maximum output tokens).
* The seed for each call is derived from (round, problem, call kind) and recorded.
* No repairs. No retries for bad output: a bad output is data.
* A call that fails for infrastructure reasons (Ollama down, HTTP error, power-off) produces no saved
  output. It is re-run with the same seed. Such a re-run is not a retry of bad output.
* Thread count and parallelism are chosen once, from the speed test on the toy problems (§9). They are
  recorded in the manifest and kept fixed.

## 5. Parsing (developed on 5 self-written toy problems only, then frozen)

* **Solution:** the largest fenced code block, or the raw text if there is none. The candidate module is
  the official prompt followed by that code, so the prompt's imports and helper functions exist (the
  usual HumanEval "prompt + completion" convention). The model's own `def` replaces the stub.
  - `MODEL_FAILURE`: the reply was cut off (`done_reason=length`) or the code does not parse.
  - A `MODEL_FAILURE` solution is **excluded from all rate denominators** and reported separately.
* **Tests:** each line of the code block (or raw reply) that starts with `assert` is parsed on its own. A
  line is a valid assert only if all of the following hold:
  - it parses as exactly one `assert` statement;
  - it calls the entry-point function;
  - it uses only literals, the entry-point name, operators (except `**`), comparisons, subscripts and a
    fixed list of pure builtins (`abs len round sorted list tuple set dict str int float bool sum min max
    all any isinstance range reversed enumerate zip type`);
  - it has no attribute access, comprehension, lambda, import or other name.

  This restriction keeps model-written test code from reaching anything inside the trusted runner. The
  first 10 valid asserts are kept; other lines are counted and ignored.

## 6. Verdicts

The kept asserts become the body of `check(candidate)`. They run in the existing trusted, no-network Docker
runner (`evaluation/humaneval_official.score_code`). The solution runs in its sandboxed child process.

| Test verdict | Rule |
|---|---|
| ACCEPT | at least 1 valid assert, and the whole suite passes |
| REJECT | at least 1 valid assert, and any assert fails or raises, or the candidate crashes or times out |
| NO_VERDICT | no valid assert, or the test reply was cut off (`done_reason=length`) |

`SANDBOX_ERROR` is infrastructure: the scoring job is re-run and never counted as a verdict.

**Ground truth for each solution:**
* primary: HumanEval+ (`plus_limits`, numpy shim);
* secondary: original HumanEval.

A solution is *officially correct* if the status is PASS and *officially wrong* if it is FAIL, TIMEOUT or
WRONG_INTERFACE.

**Test validity:** every A and B suite is also run against the canonical solution. A wrong accept is then
classified:
* **tests valid, missed the bug:** the suite passes the canonical solution;
* **tests themselves wrong:** the suite fails the canonical solution, so it encodes wrong behaviour that
  the wrong solution shares.

## 7. Metrics

Unit of analysis: one (problem, round) solution that is not a `MODEL_FAILURE`.

* **Primary, separately for A and B:** among officially wrong solutions,
  `ACCEPT / (ACCEPT + REJECT)`. Also reported with NO_VERDICT in the denominator:
  `ACCEPT / (ACCEPT + REJECT + NO_VERDICT)`.
* **Secondary:**
  - false reject rate: among officially correct solutions, `REJECT / (ACCEPT + REJECT)`;
  - share of accepted solutions that are wrong: `wrong ACCEPT / all ACCEPT`;
  - paired A vs B: on officially wrong solutions with a verdict from both A and B, the difference
    `accept rate B - accept rate A`, plus the discordant counts (A accepts only, B accepts only);
  - wrong-accept split: "tests valid but missed the bug" vs "tests themselves wrong".
* Everything is computed for the primary ground truth, and again for the secondary one.

## 8. Uncertainty and reporting thresholds

* 95% intervals by **cluster bootstrap over problems**: resample the 163 problems with replacement, keep all
  rounds of each, and recompute the ratio. 10,000 resamples, seed 20261227, percentile intervals.
  Problems, not single samples, are resampled because the rounds of one problem are correlated.
* A rate is reported only when its denominator has **at least 30 wrong solutions with a verdict, coming
  from at least 20 different problems**. Below that, only counts are given. The rule is the same for each
  rate's own denominator; for the false reject rate it applies to correct solutions with a verdict.
* No rate is calculated until all rounds are finished, or until the user says to stop. The reports between
  rounds give progress and errors only.

## 9. Execution

* Order per round: generate all calls of the round, then score the round with parallel sandboxes.
  Generation and scoring never run at the same time.
* Thread count and number of parallel requests: chosen from a speed test on the toy problems (physical vs
  logical cores; 1, 2 and 4 parallel requests). The highest total tokens/second without swapping wins.
* Every call and every scoring result is saved immediately, written atomically (temp file, fsync,
  rename). A resume skips completed items and redoes unfinished ones, so a power-off at any point loses at
  most the calls in flight.
* Guards: before each call and each scoring job, the runner pauses while:
  - available RAM is below 1.5 GiB;
  - swap use has grown by more than 512 MiB since start;
  - the CPU package is within 10 °C of its critical temperature;
  - a `PAUSE` file exists in the run directory.
* **Stopping:** only at the end of a round, decided by time (`--max-hours`) or by the user, never by
  results.
* Estimated time per round over 12 hours: stop and ask the user before starting.

## 10. Limitations

* One small model (3B, Q4 quantized); the results say nothing about larger models.
* HumanEval and HumanEval+ may be in the model's training data.
* Tests are limited to restricted single-line asserts. Richer test styles (fixtures, loops, property
  checks) are counted as invalid lines.
* This does not measure the full Hydrameda pipeline (spec, repair, semantic checks, review). It measures
  one ingredient: self-written tests used as acceptance evidence.
* Temperature 0.7 on a CPU: seeds make calls closer to reproducible, not bit-identical.

## Amendment 1 (2026-12-27 19:35 IST, during round 1, before any rates were seen)

* **Change:** round 1 is the final dataset for the first report. Rounds 2 and 3 are not part of it.
* **Reason:** time, decided by the user. No ACCEPT, REJECT or accept-rate figure had been computed or seen
  at that point. Only progress counts existed: 43 of 489 calls saved, 0 errors.
* **How:** the existing round-end stop (`RUN_DIR/STOP`, `evaluation/self_test/run.py:166`). It is checked
  only after a round is fully generated and scored, so round 1 is unaffected and round 2 does not start.
* **Later rounds**, if run, are a separate follow-up and will be reported whatever they show.
* **Analysis unchanged:** everything in sections 6–8 still applies, including the reporting gate (at least
  30 wrong solutions with a verdict, from at least 20 problems). With one round the problem-cluster
  bootstrap resamples problems that have one unit each. Below the gate, only counts are reported and the
  result is labelled a pilot.
* **Timeout check:** the per-request timeout is 1,800 s (`evaluation/self_test/ollama_client.py:21`). With
  `stream: false` it caps the whole request, including any queueing. A 1,024-token reply at about
  2.5 tokens/s per request (4 parallel, about 10 tokens/s in total) needs about 7 minutes, so the timeout is
  long enough. 0 timeouts at the time of this amendment.
* **Note on resume:** this amendment moves HEAD past the run's frozen commit `1c916e9`. A `--resume` of
  run 1 (for example after a power-off) would then be refused by the commit check. In that case it must be
  run from a checkout of `1c916e9` (code unchanged; this commit only edits this document).

## Amendment 2 (2026-12-28 21:20 IST, before any data from either new model exists)

Two more models are added as **separate, planned follow-up studies**. At the time of writing, no
generation call has been made to either model for this experiment, so no accept, reject or correctness
figure of either exists. The 3B data, prompts, frozen parser and scoring rules are not changed.

### Models, in this order

| Order | Model (Ollama tag) | Quantization | Digest |
|---|---|---|---|
| 1 | `qwen2.5-coder:7b` (7.6B, qwen2) | Q4_K_M | `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364` |
| 2 | `deepseek-coder:6.7b-instruct-q4_K_M` (llama arch.) | Q4_K_M | `af6da0444f840521d9ea73f57c483cd6c90745d7ee24ef882a38d4688985f3f5` |

Both were already installed. No downloads, no cloud calls; the local Ollama on loopback only. Each run's
manifest records the digest, quantization and Ollama version again, and a resume refuses a changed digest
(`evaluation/self_test/run.py`).

**Why DeepSeek:** to test whether the pattern holds outside the Qwen family. It was chosen before any
Qwen 7B rate was seen.

### Same material and rules as the 3B study

* The same 163 problems (HumanEval/32 excluded), pinned datasets, prompt templates (same
  `prompt_version`), `temperature 0.7`, `num_ctx 4096`, `num_predict 1024`, frozen parser, assert
  restrictions, verdict rules, ground truths (HumanEval+ primary, HumanEval secondary), sandbox and guards.
* **Two rounds per model.**
* Each model's own built-in Ollama chat template and default system prompt are used, as for the 3B model.
  DeepSeek's default system prompt restricts it to computer-science questions; it is not removed, because
  the prompts must stay unchanged.
* **New seeds per model:** seed = `sha256(f'{model_tag}|{round}|{task_id}|{kind}')[:4] & 0x7fffffff`, recorded
  per call and checked by the integrity check. The 3B rule (no model prefix) is unchanged for the 3B data.
* Thread count and parallelism are chosen per model from the toy speed test, then fixed.

### Order of work and gates

1. Commit this amendment. Then the only code change allowed: model selection and the per-model seed
   prefix (plus tests). That commit is recorded as **frozen** in each run's manifest. Runs are started
   from a detached checkout of that commit, so later doc commits do not block a resume.
2. **Toy checks per model, on the 5 toy problems only:** speed (1, 2, 4 parallel requests), memory and
   swap, CPU temperature, frozen-parser success on the replies, and whether the 1,800 s request timeout is
   long enough. **Stop and ask the user** if the estimated time per round is over 12 hours, the machine
   swaps, or the frozen parser fails on most replies. Prompts and parser are never changed to fix this.
3. Qwen 7B: both rounds, then its integrity check (`report.py integrity`, counts only).
4. Only after the Qwen 7B integrity check passes: DeepSeek toy checks, then its two rounds.
5. No Qwen 7B rate is calculated until DeepSeek's run has started. No DeepSeek rate is calculated until
   its two rounds and its integrity check are finished.

**Stopping early:** a run may stop only at the end of a full round, only for time, and only if this is
decided before any of that model's rates have been seen. Otherwise both rounds are run.

### Analysis, per model

* **Primary, per model, separately for tests A and B:** the wrong-accept rate
  (`ACCEPT / (ACCEPT + REJECT)` among officially wrong solutions) and the correct-reject rate (false reject
  rate: `REJECT / (ACCEPT + REJECT)` among officially correct solutions), at the **100% pass mark**, which
  is the pre-registered suite verdict of section 6. HumanEval+ ground truth. Same reporting gate (at least 30
  solutions with a verdict in the denominator, from at least 20 problems; else counts only). 95% intervals
  by cluster bootstrap over problems (10,000 resamples, seed 20261227, both rounds of a problem kept
  together).
* **Planned test, tests B only: 90% vs 100% pass mark.** A suite passes at the 90% mark when at least 90%
  of its asserts pass the solution when each assert is run alone (`report.py asserts-solution`); the 100%
  mark here uses the same per-assert data, so both marks are compared on the same footing. Reported per
  model: the wrong-accept rate and the correct-reject rate at each mark, and the paired differences
  (90% minus 100%), with problem-cluster bootstrap 95% intervals. The question is whether the 90% mark
  lowers the correct-reject rate, and by how much it raises the wrong-accept rate. **This test was
  suggested by the 3B data** (exploratory section 3.3 of `docs/SELF_TEST_REPORT.md`: for B, 90% gave
  4 of 35 wrong accepted and 63 of 128 correct rejected, against 3 and 84 at 100%). For the 3B model it
  stays exploratory; for the two new models it is pre-registered here.
* **Secondary, per model:** share of wrong asserts (asserts that fail the reference solution when run
  alone); share of broken suites (suites with at least one such assert); filtered suites (wrong asserts
  removed using the reference, then wrong-accept and correct-reject rates). Filtered suites use the
  official answer and are not a usable method, as in the 3B report.
* Everything else in sections 7 and 8 is also reported for each model.

### Reporting and pooling

* Results are reported **whatever they show**, including null or unfavourable results and runs that stop
  early.
* **No pooling between any of the three models** (3B, Qwen 7B, DeepSeek): no combined rate, interval or
  test. They are shown side by side in `docs/SELF_TEST_MODEL_COMPARISON.md`.
* The 3B study used one round; the new models use two. Side-by-side figures say so.

### Added limitations

* **Model age:** `deepseek-coder:6.7b-instruct` is an older model generation (2023) than Qwen2.5-Coder
  (2024). Differences may reflect age and training data, not only family.
* Two models per family at most, all Q4_K_M quantized and under 8B parameters; no claim about larger or
  unquantized models.
* The frozen parser and prompts were developed on the 3B model's toy replies; another model's output
  style may suit them less well. Parser drop counts are reported per model.

## Amendment 3 (2026-12-28 22:05 IST, before any Qwen 7B or DeepSeek experiment data exists)

* **Change, memory guard only (section 9):** the runner now pauses when available RAM is below **4 GiB**,
  or when swap has grown by more than **512 MiB and** available RAM is below **6 GiB**. Before, it paused
  below 1.5 GiB available or on any swap growth over 512 MiB. The temperature guard (within 10 °C of
  critical) and the PAUSE file are unchanged. A pause that lasts more than 20 minutes is now logged again
  every 20 minutes with its current reason. Approved by the user.
* **Reason:** on this laptop swap is zram (compressed RAM). With Qwen 7B at 4 parallel requests, the toy
  round grew swap by 118 MiB in about 5 minutes at `vm.swappiness=100`, and by 399 MiB in 7.5 minutes at
  `vm.swappiness=10`, while at least 11 GiB of RAM stayed available. The old rule would have paused the
  run with no memory pressure, probably for good, because zram use rarely shrinks.
* **Not changed:** prompts, seeds, parser, scoring, settings, problems, analysis. Only the toy problems
  had been run on the new models when this was decided (speed, parser and timeout checks).
* `vm.swappiness=10` was set by the user for the runs; it does not affect results. It resets on reboot
  and must be set again before a resume.
* The commit with this change is the new frozen commit for both new models.

### Correction to the Amendment 2 and 3 times (added 2026-12-28, after the Qwen 7B run started)

The times in the two headings above were estimated and are wrong. The commit times are authoritative:
Amendment 2 is commit `a8cc106` at 21:16:29 IST and the seed change is `0e6a1a6` at 21:17:42; Amendment 3 is
commit `61a7d07` at 21:57:17 IST. The Qwen 7B run started at 21:57:36 IST from `61a7d07` (its manifest),
so both amendments were committed before any Qwen 7B experiment data existed. Only the headings' times
were wrong; nothing else is changed.

## Amendment 4: cross-model judging (written 2026-12-29, while DeepSeek round 1 runs)

**State when written.** DeepSeek is generating round 1. No DeepSeek accept, reject or correctness figure
has been computed, and no cross-model figure of any kind exists. The 3B and Qwen 7B own-test rates are
already known (3B report; Qwen 7B planned analysis, `dfd76de`). This method was designed after seeing
those, so it is not blind to them. It uses saved data only: **no new generation**, prompts, parser,
seeds and scoring rules unchanged, and it runs only after DeepSeek passes its integrity check.

**Question.** Does agreement between the other models judge a solution better than its own tests?

**Method, for a solution from model M** (3B, Qwen 7B or DeepSeek). Only the other two models are used.

1. **Inputs.** Take every assert the frozen parser kept from the other two models' tests A and B, in
   suites that got a verdict, all rounds, for the same problem. From each, take every call to the entry
   point whose positional arguments and keyword values are all Python literals. Only the arguments are
   used; the asserts' expected values, comparisons and the rest of each assert are ignored. Inputs are
   de-duplicated per problem by the canonical form below.
2. **Expected value.** Run every saved solution of the other two models for that problem (all rounds,
   MODEL_FAILURE solutions excluded) on the input. A solution *runs* on an input if it returns a value
   within the time limit; one that raises, times out or returns a non-literal does not run there. **Keep
   the input only if at least one solution from each of the two models runs, and every solution that
   runs gives the same output.** That output is the expected value.
3. **Verdict.** With **at least 3 kept inputs**: ACCEPT if M's solution runs on every kept input and
   gives the expected value on each; otherwise REJECT (raising or timing out counts as a mismatch).
   With fewer than 3 kept inputs: **NOT SURE**.
4. **Same output.** Return values only, compared by a canonical form: the repr of the value, with dict
   items and set elements sorted by their own canonical form, so types count (`1`, `1.0` and `True`
   differ) and floats must match exactly. **Sensitivity analysis** (planned, not primary): floats rounded
   to 9 decimal places before comparing.
5. **No official tests or answers are used in the method.** The candidate module is the official prompt
   (signature and docstring) plus the solution, as for the own tests. Official tests and canonical
   solutions are used only to score the method.

**Execution.** The trusted HumanEval runner, unchanged, in the no-network sandbox. A trusted `check()`
calls the solution on up to 10 inputs per container and reports short hashes of each output's canonical
form through the runner's failure detail, the same channel as the existing assert audit
(`asserts.probe_source`). The solution runs in the child process and only literal values come back.
Limits are the runner's defaults (10 s per call), with 150 s per container. Infrastructure errors are
retried up to 3 times and never counted as a pass or a fail. The run is niced; it never pauses or
interrupts a generation run.

**Analysis, per model separately** (never pooled; 3B has 1 round, the others 2):

* Units: M's solutions with a HumanEval+ verdict (primary ground truth), not MODEL_FAILURE. HumanEval is
  secondary.
* For the cross-model verdict and for M's own tests A and B, on the same units:
  - wrong accepted, `ACCEPT / (ACCEPT + REJECT)` among wrong solutions;
  - correct rejected, `REJECT / (ACCEPT + REJECT)` among correct solutions;
  - NOT SURE counts (NO_VERDICT for own tests), and the wrong-accept rate with NOT SURE in the
    denominator.
* Paired differences, cross-model minus own A and cross-model minus own B, on units where both give a
  verdict.
* 95% intervals by problem-cluster bootstrap (10,000 resamples, seed 20261227), with the same reporting
  gate (30 in the denominator, from 20 problems; else counts only).
* **Agreement on a wrong answer:** among kept inputs, how often the agreed value differs from the
  HumanEval+ canonical solution's output on that input. Inputs where the canonical raises or times out
  are reported separately as out of domain. Also: how many cross-model ACCEPTs of wrong solutions rest
  on such an input, and how many REJECTs of correct solutions rest on a wrongly agreed value.
* **Related mistakes:** 3B and Qwen 7B are from the same family (Qwen2.5-Coder). When DeepSeek is judged,
  both judges are Qwen models, whose mistakes may be correlated, so their agreement may be a weaker
  check. This is stated beside every DeepSeek figure. Agreement on a wrong answer is also reported
  separately for each judging pair.

**Reporting.** Results are reported whatever they show, in `docs/SELF_TEST_MODEL_COMPARISON.md` and the
committed outputs, including the number of kept inputs per problem and every infrastructure error.

### Amendment 4a (2026-12-29, before any cross-model run; no cross-model result had been seen)

The cross-model judging has not been run on any study data. Only synthetic fixtures and one toy problem
have been scored. Two changes to how outputs are compared, made before any run:

* **Canonical form made unambiguous** (`evaluation/self_test/crossmodel.py`, `CANON_SRC`). It is now the
  repr of a nested `(type name, payload)` tuple tree. Dict items and set/frozenset elements are sorted by
  their own canonical form, so key order and set iteration order (which changes with `PYTHONHASHSEED`)
  do not matter at any depth. Lists and tuples keep their order, and container types stay distinct.
  The first version already sorted dicts and sets, but joined strings with `,` and `:`, so an unusual
  string inside a value could in principle make two different values look the same.
* **Fresh input per call, twice over.** The trusted runner already re-sends `repr(args)` for every call,
  and the child rebuilds the arguments with `literal_eval` (`evaluation/humaneval_runner.py:85`,
  `evaluation/humaneval_child.py:49-50`). Every solution also runs in its own container. The trusted
  `check()` now also passes `copy.deepcopy` of each input. A solution that changes its argument cannot
  affect a later call or another solution.

Tests (synthetic data only, in `tests/test_self_test.py`):
`test_crossmodel_canon_ignores_dict_and_set_order_at_any_depth`,
`test_crossmodel_canon_stable_across_hash_seeds` (PYTHONHASHSEED 0, 1, 2, 42 and 12345: same hash under
every seed, while plain set order did change), `test_crossmodel_each_call_gets_a_fresh_input` and
`test_trusted_runner_proxy_rebuilds_arguments_per_call`.

**The cross-model result will be reported whatever it shows**: favourable, unfavourable or null,
including every NOT SURE, infrastructure error and agreement on a wrong answer.

## Amendment 5 (2026-12-29 18:39 IST, during DeepSeek round 1; no DeepSeek or cross-model rate seen)

**Decision.** DeepSeek stops after round 1. Round 1 is generated and scored in full; round 2 does not
start. **Round 1 is DeepSeek's final data for this paper.** Any later DeepSeek round will be a separate,
labelled follow-up and will not be merged into the figures reported here.

* **Reason: time only.** The paper is due Thursday, and with the heat guard pausing often, round 2 would
  take about 9–11 more hours. Decided by the user.
* **State when decided.** DeepSeek had 359 of 489 round-1 calls saved. No DeepSeek accept, reject,
  correctness or assert figure, and no cross-model figure of any kind, had been computed or seen. The
  integrity check has not run yet.
* **How.** The runner's existing round-end stop: `RUN_DIR/STOP` was created at 2026-12-29 18:38:56 IST.
  The runner checks it only after a round has been generated, scored and written to `rounds/rN.json`
  (`evaluation/self_test/run.py:172`), so no call in progress is interrupted. No code changed. This meets
  Amendment 2 item 5: the stop comes after a full round, only for time, and before any of DeepSeek's
  rates are seen.
* **Rounds per model in all reports:** 3B 1 round, Qwen 7B 2 rounds, DeepSeek 1 round. Data from
  different models are never pooled.

**Cross-model test (Amendments 4 and 4a), unchanged.** Its rules already say "all rounds" for inputs and
for the judges' solutions. With one DeepSeek round:
* when DeepSeek judges, it contributes one saved solution per problem (as 3B does), so "at least one
  solution from each model runs" needs that one solution to run;
* its inputs come from its round-1 asserts only;
* when DeepSeek is judged, its 163 round-1 solutions are judged.
No threshold, rule or comparison changes.

**DeepSeek planned analysis, unchanged** (Amendment 2): wrong accepted and correct rejected at the 100%
mark for tests A and B; B at 90% vs 100%, paired; wrong asserts, broken suites, filtered suites; 95%
intervals by problem-cluster bootstrap (10,000 resamples, seed 20261227); intervals only when the
denominator has at least 30 solutions from at least 20 problems, otherwise counts only.

**Added, exploratory: 3B vs Qwen 7B, correct code rejected, paired by problem.** Defined here, after the
two models' unpaired rates were already known (3B report; `dfd76de`), so it is exploratory, not planned.
* For tests A and B separately, at the 100% mark, HumanEval+ ground truth.
* A problem is included if both models have at least one officially correct solution with an ACCEPT or
  REJECT verdict from that test. For each model, p = share of those solutions that were rejected (Qwen 7B
  averages over its two rounds; 3B has one solution). The difference d = p(Qwen 7B) − p(3B).
* Report the mean of d over included problems and the number of problems, with a 95% interval from the
  same problem bootstrap. Sensitivity: Qwen 7B round 1 only, so both models have one solution per problem.
* Report it whatever it shows.

**Reporting.** All results are reported whatever they show, in `docs/SELF_TEST_MODEL_COMPARISON.md`.
Model age (DeepSeek-Coder 6.7B is older than Qwen2.5-Coder) and the shared Qwen family of the other two
models remain stated limitations.

## Amendment 6 (2026-12-29 23:40 IST, before any Granite call on a study problem)

**Added late: IBM Granite, to test another model family.** Granite is added after every other self-test
result had been seen: the 3B, Qwen 7B and DeepSeek own-test rates, the 90%-vs-100% test and the
cross-model judging (`docs/SELF_TEST_MODEL_COMPARISON.md`). It is not blind to them, and its figures are
reported as a late addition. Decided by the user.

* **Model:** `granite4.1:3b`, digest `6fd349357287c7ffc9e38189a93b48ea175d24fc566b38f09cfc564fb7f303eb`,
  quantization Q4_K_M, 3.4B parameters, family `granite`, 2,099,520,281 bytes. Installed about two days
  before this amendment, not by this study.
* **One round.** Same 163 problems, prompts (version `1d5884f057349f87`), options (temperature 0.7,
  `num_ctx` 4096, `num_predict` 1024, `num_thread` 8, 4 parallel requests), seed rule (model tag as the
  seed prefix, as in Amendment 2), frozen code (`61a7d07`), parser, scoring, guards and reporting gate.
* **Toy checks first** (5 toy problems): speed, memory, temperature, parser success and request timeout.
  Stop if the parser fails on most replies or the round would take more than 12 hours.
* **Same analysis as DeepSeek:** wrong accepted and correct rejected at 100% for A and B; B at 90% vs
  100%, paired; wrong asserts, broken suites, filtered suites; 95% problem-bootstrap intervals; counts only
  below 30 solutions from 20 problems. No Granite rate is computed before its integrity check passes.
* **Never pooled** with any other model. **The cross-model test stays at three models** (3B, Qwen 7B,
  DeepSeek); Granite is neither judged by it nor used as a judge.
* **Hard stop:** 2026-12-30 15:00 IST. If Granite's round is not complete by then, the data are kept and
  no rate is computed or reported.
* **Reported whatever it shows**, in a separate Granite section of `docs/SELF_TEST_MODEL_COMPARISON.md`.
