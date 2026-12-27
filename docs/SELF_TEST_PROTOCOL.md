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
