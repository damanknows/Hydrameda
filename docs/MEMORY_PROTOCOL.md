# Memory experiment: protocol

Written on 2026-12-29 on branch `exp/memory`, cut from `origin/main` at `9d071f0`. No model was
called and no experimental data exists. Nothing in Hydrameda's product code is changed on this branch.
The only code added is the offline retrieval check in `evaluation/memory/` (§2).

**Status: not ready to run.** On current main a lesson from a repaired task cannot reach a later
prompt, and the lesson Hydrameda writes does not describe the bug (§1). The fixes in §9 must land, be
tested and be frozen in one commit before the pilot (§6) starts. This protocol names that commit in an
amendment before any pilot call.

## 1. How a lesson moves through Hydrameda today (origin/main 9d071f0)

### 1.1 Extraction

* The graph ends every run with `consolidator → experience_extractor → END`
  (`langgraph_engine/graph.py:2044-2045`). The node is `node_experience_extractor`
  (`graph.py:1840`). It calls `SkillExtractor.extract_from_execution` and
  `ExperienceExtractor.extract_from_execution` on the final state.
* `ExperienceExtractor` (`experience_engine/experience_extractor.py:24-189`) has no general
  extraction. It has four fixed templates, each triggered by keywords in the final state:
  1. prohibitions mentioning JWT, or specification violations (`:35-73`);
  2. technical pass with a semantic failure (`:75-113`);
  3. "permission denied" or "read-only" in stderr (`:115-148`);
  4. "import" or "stub" in the error or in `error_analysis` (`:150-187`).

  The title, description and steps are the same text every time. Only the `evidence` string names
  the task. Nothing records which test failed, what the bug was, or what the repair changed.
* `SkillExtractor` (`experience_engine/skill_extractor.py:24-139`) also has three fixed templates:
  HMAC, `test_module.py` present, and worktree present.

### 1.2 Filtering

* Each template is checked with `LearningPolicy.validate_candidate_lesson` (`learning_policy.py:96-148`):
  evidence must be present, no code, description of at least 15 characters, and no "universal template"
  phrases. The node checks again (`graph.py:1870-1879`), and `KnowledgeStore.add_record` checks a third
  time (`knowledge_store.py:74-88`).
* **Outcome stamp.** Every template stamps a fixed outcome that depends on the type of failure, not on
  how the task ended: templates 2–4 always stamp `SEMANTIC_VIOLATION` or `VERIFICATION_FAILURE`
  (`experience_extractor.py:88, 124, 162`). Template 1 stamps `VERIFIED_SUCCESS` whenever there are no
  specification violations, even when the task failed (`:48`).
  `SkillExtractor` counts a task as verified when `verifier_exit_code == 0` (`skill_extractor.py:33`),
  but the verifier sets the exit code from the technical checks alone (`graph.py:1313`). A task that
  failed semantic compliance therefore still yields `VERIFIED_SUCCESS` skills.
* **IDs.** Every record ID ends in `task_id[:8]` (`experience_extractor.py:52, 92, 128, 166`;
  `skill_extractor.py:49, 87, 118`), so tasks that share an 8-character prefix overwrite each other.
  The live store already shows this: `SKILL-IMPORT-bench-se` comes from `bench-seceval-001` and
  `SKILL-HMAC-bench-se` from `bench-seceval-002`.

### 1.3 Storage

* There is one JSON file for all runs: `$HYDRAMEDA_EXPERIENCE_STORE`, or else
  `$HYDRAMEDA_ROOT/logs/experience_store.json` (`knowledge_store.py:38-44`). The node opens it with
  `KnowledgeStore()` (`graph.py:1882`).
* The four curated seed records are written only when the store is empty (`knowledge_store.py:34-35, 149-249`).
* `save()` rewrites the whole file without a lock or atomic rename, and ignores `OSError`
  (`knowledge_store.py:59-72`). Two runs in parallel can lose each other's records.
* Confidence halves every 30 days (`models.py:99-108`). Queries drop records below 0.30
  (`knowledge_store.py:125-127`), so a 0.9 record disappears after about 48 days without revalidation.

### 1.4 Retrieval and prompt

* `node_rag_retriever` (`graph.py:584-635`) builds the keywords and calls
  `ExperienceRetriever().retrieve` (`graph.py:616-618`). The intended source of keywords,
  `task_analysis.keywords`, is capped at 15 tokens (`graph.py:537-540`). That cap never applies,
  because `spec_analyzer` runs **after** `rag_retriever` (`graph.py:1984-1986`). The fallback is
  every token of three or more characters in the prompt.
* `KnowledgeStore.query` (`knowledge_store.py:109-147`) returns a record when any keyword equals a
  tag, or when any keyword is a **substring** of the title or description (`:136-138`). Stop words
  such as "the", "that" and "list" count as matches.
* The trust filter `is_trusted_record` (`experience_retriever.py:22-24`, applied at `:95`) keeps a
  record only if it is one of the four curated IDs or its outcome is `VERIFIED_SUCCESS`.
* Records are ranked by the number of keywords that occur as substrings, then by confidence
  (`experience_retriever.py:27-29, 94-97`). `RelevanceFilter` (`relevance_filter.py:100-114`) then
  needs only one shared word. There is no threshold: the top 2 are always used if they exist
  (`experience_retriever.py:113-116`).
* The two lessons go into `state["retrieved_lessons"]` (`graph.py:620`). The architect rebuilds them
  (`graph.py:687`), and `ContextFirewall` puts them under "CATEGORY 4: RETRIEVED LESSONS LEARNED"
  (`context_firewall.py:86-94`). Only the architect prompt gets lessons. The coder and the repair agent
  do not.

### 1.5 A second memory channel: the vault

* The consolidator writes a report for every task to `Lessons-Learned/<task>-report.md`, holding the
  prompt, status and file names. When the task was consolidated and passed, the report is labelled
  trusted, and `Specs/<task>.md` is relabelled verified (`graph.py:1813-1829`). The vault index is then
  rebuilt (`graph.py:1832`).
* Every later run puts the 3 nearest trusted vault notes into the architect prompt
  (`graph.py:596`; `langgraph_engine/preprocessor.py:109-112, 154-161`). Task A's specification can
  therefore reach task B through the vault in **every** condition, including "no lesson".

### 1.6 Can a lesson from a task that failed, was repaired and then passed reach a later prompt?

**No.** I checked this offline by calling both extractors on a final state shaped like a
fail → repair → pass run (`status=PASSED`, `verifier_exit_code=0`, `repair_count=1`, with the
`error_analysis` that the error analyser leaves behind, which the verifier does not clear on a pass,
`graph.py:1316-1318, 1411`). I then stored the result and retrieved it for a related task:

| first failure | lessons extracted | outcome stamped | trusted | lessons in the next prompt |
|---|---|---|---|---|
| `ASSERTION_FAILURE` (a logic bug) | none | n/a | n/a | the curated `LESSON-ANTI-STUB` and `LESSON-ANTI-JWT` |
| `IMPORT_ERROR` | `LESSON-IMPORT-RES-repair-d` | `VERIFICATION_FAILURE` | no | the same two curated lessons |

* A repaired logic bug produces no lesson at all. A repaired import error produces the fixed
  import-isolation template, stamped as a failure, and the trust filter removes it.
* Only the two generic skills (`SKILL-IMPORT-…`, `SKILL-WORKTREE-…`) are stored as trusted. Neither says
  anything about the bug.
* The live store `~/hydrameda/logs/experience_store.json` agrees: all 11 task-derived lessons it holds
  are stamped `SEMANTIC_VIOLATION` or `VERIFICATION_FAILURE`, so none of them can be retrieved. The run
  `test-repair-success-01` stored only the two generic skills.
* The vault (§1.5) does carry the repaired task's report and spec forward, but no lesson. The report
  says how many repairs were used and does not say what was wrong.

## 2. Offline retrieval check (no model)

Code: `evaluation/memory/lesson_bank.py` (20 lessons, each with a `near` and a `far` related task) and
`evaluation/memory/retrieval_offline.py`. Results: `evaluation/memory/results/retrieval_offline.json`.

I wrote the lessons and prompts once, before the first run, and did not change them afterwards. Each
lesson covers one bug type, such as an inclusive range, a mutable default argument, float equality or
path traversal. Each related task asks for a *different* function that is prone to the same bug, and
does not name the bug.

* `near` uses the same domain words as the lesson.
* `far` uses other words: same bug, different vocabulary.

The 20 lessons are stored beside the four built-in seeds in a temporary store. Each prompt then goes
through `ConstraintCompiler.compile` and `ExperienceRetriever.retrieve`. The top 2 lessons are what
reach the prompt.

Reproduce with:

```
python -m evaluation.memory.retrieval_offline
```

| setting | prompts | right lesson ranked 1st | right lesson in prompt (top 2) | right lesson anywhere | prompts with a wrong lesson in the top 2 | prompts with a curated seed in the top 2 |
|---|---|---|---|---|---|---|
| failure provenance (as extracted today) | 40 | 0 | **0** | 0 | 14 | 14 |
| trusted provenance, `near` | 20 | 9 | **11** | 19 | 18 | 2 |
| trusted provenance, `far` | 20 | 1 | **2** | 9 | 19 | 4 |
| trusted provenance, all | 40 | 10 | **13 (33%)** | 28 | 37 | 6 |

(The 15-token cap and the full token list give the same numbers. As §1.4 explains, the graph uses the
full list.)

What this shows:

* **As lessons are stored today, retrieval is 0 of 40.** The trust filter removes every lesson that
  carries failure provenance.
* **Even when the lessons are marked trusted, the right lesson reaches the prompt for 13 of 40 related
  tasks**: 11 of 20 when the task shares the lesson's words, and 2 of 20 when it does not. Matching is
  on words, not on bug type.
* **The prompt is polluted.** 37 of 40 prompts get at least one lesson for a different bug, because the
  top 2 are always used. The curated JWT lesson matches through stop-word substrings and reaches 14 of
  40 unrelated prompts even when no other lesson can be retrieved. It wins ties because of its 0.99
  confidence.
* So the "no lesson" condition of §4 is not empty on current main: the curated seeds leak into it.

This check measures only the matching code. It says nothing about whether a lesson, once in the prompt,
changes the code. That is the question for the experiment below. For this reason the experiment puts
the lesson into the prompt directly and does not use retrieval (§4).

## 3. Question

When Hydrameda has failed on a task, repaired it and passed, does the lesson it writes help it pass a
**different** task that has the same type of bug?

The comparison is between the lesson Hydrameda writes, no lesson, an unrelated lesson, and a lesson a
person writes.

## 4. Design

### 4.1 Pairs

There are **30 pairs (A_i, B_i)**. A_i and B_i have the same type of bug, for example an inclusive
upper bound or `split(' ')` on runs of spaces. They are different functions with different names,
domains and wording, so that B_i's code cannot be copied from A_i's.

* All tasks are written for this experiment and are not taken from public benchmarks, to limit
  training-data overlap.
* Each task has a prompt in Hydrameda's usual form ("Implement f(...) in module.py with pytest tests").
* Each task has a **hidden test file**. It always includes at least one test that fails on the bug
  type, and also has ordinary tests.
* Candidates are drawn from a pool of at least 45 written pairs. Selection is described in §6.

### 4.2 Conditions (applied to B_i only)

| code | condition | lesson in CATEGORY 4 of the architect prompt |
|---|---|---|
| C0 | none | the standard "no failure warnings" line |
| C1 | Hydrameda | the lesson Hydrameda wrote from its fail → repair → pass run on A_i (§5.1) |
| C2 | unrelated | the C1 lesson of pair π(i), where π is a fixed derangement, committed before any run, chosen so that the bug type of π(i) differs from the bug type of i |
| C3 | human | a lesson about A_i's bug written by a person who has seen A_i and its failure, but not B_i or any hidden test |

* All four conditions use the same slot and the same formatting. The provenance line is neutralised
  to the same text for every condition, so the label does not reveal the source.
* Lessons are capped at 120 words. The C3 writer is told that cap. The C1 and C2 texts are taken as
  produced. Their lengths are recorded and reported.
* No other memory reaches the prompt in any condition: no curated seeds, no vault notes, no store left
  over from earlier runs (§9 fixes F8 and F9).
* **Why the lesson is injected and not retrieved:** §2 shows that retrieval would deliver the right
  lesson for only a third of tasks. Mixing that in would hide whether the lesson's content helps.
  Retrieval is a separate question, already measured offline. It gets a later arm once matching is
  fixed (F7).

### 4.3 Attempts

* **5 attempts** per pair and condition, so 30 × 4 × 5 = **600 Hydrameda runs** on B tasks.
* Attempt k of pair i uses the same seed in all four conditions (`seed = H("final", i, k)`). The seeds
  are disjoint from the pilot and lesson-generation seeds. So for a given pair and attempt, the only
  difference between conditions is the lesson text.
* Every attempt starts from scratch: a new worktree from the same base commit, a new empty store opened
  read-only, a new empty vault and LanceDB directory, and no checkpoint reuse.
* The run order is a random interleaving of all 600 runs, generated from a seed committed in advance.
  This spreads any drift in the machine or the model server evenly across conditions.
* One local model, pinned by digest, with fixed generation settings. The model is named in the
  amendment that freezes the code. It is not chosen on the basis of any memory result.
* Hydrameda runs as it normally does, including its own generated tests and up to 3 repairs.
* An infrastructure failure, such as the server going down, is re-run with the same seed. Bad model
  output is data and is never re-run.

### 4.4 Hidden tests and scoring

* Hidden tests never enter a prompt, the worktree, Hydrameda's verifier or any lesson. Before any
  final run, a leak check confirms that no hidden-test line and no B_i identifier appears in any of the
  120 lesson texts (30 pairs × C1, C2, C3; C0 is empty) or in any prompt.
* After each run, a separate scorer copies `module.py` into a fresh sandbox and runs the hidden tests
  there. The scorer sees only attempt IDs. The mapping from condition to attempt stays in a sealed
  manifest until all 600 runs are scored.
* **Primary outcome:** the final `module.py` passes all hidden tests (1 or 0).
* **Secondary outcomes:**
  - the code before any repair passes the hidden tests (needs F11);
  - the number of repair cycles used;
  - Hydrameda's own verdict compared with the hidden verdict;
  - wall time and tokens.

## 5. Making the lessons (before any B attempt)

### 5.1 C1: Hydrameda's lesson

* Run Hydrameda on A_i with the fixed code, using generation seeds `H("lesson", i, j)` for j = 1…8.
  Stop at the first run that fails its first verification, is repaired, and whose final code passes
  A_i's hidden tests.
* The lesson that run writes, after the fixes F1 and F2, is C1 for pair i, frozen verbatim.
* If no such run happens in 8 tries, or the run writes no lesson, the pair is dropped and replaced by
  the next eligible pair from the pilot list (§6). The number dropped is reported.

### 5.2 C2: unrelated lesson

C2 for pair i is the C1 lesson of pair π(i), fixed when C1 is frozen.

### 5.3 C3: human lesson

* The writer sees A_i's prompt, the failing code and the diagnostic from the run in §5.1, and the
  repaired code. The writer does not see B_i, its hidden tests or the C1 text.
* The writer uses the same format as C1: a title, a description, up to 4 steps, and 120 words at most.

All 120 lesson texts are committed in one commit, with SHA-256 sums, before the first final run.

## 6. Choosing tasks: separate pilot attempts only

* Pilot runs use seeds `H("pilot", task, j)`. That range does not overlap the lesson-generation or
  final seeds. Pilot results are kept in `evaluation/memory/pilot/` for audit and are **never**
  combined with final data.
* The pilot runs only the C0 setting, and only the fixed code. No lesson condition runs in the pilot,
  so selection cannot favour pairs where a lesson happens to help.
* **A_i is eligible** if, in 6 pilot runs, at least 1 is a fail → repair → pass run whose first failing
  code fails the hidden test for the bug type. Without such a run there is nothing to learn from.
* **B_i is eligible** if, in 6 pilot runs under C0, between 1 and 4 final outputs pass all hidden tests.
  That leaves room to improve and to get worse.
* **Pair selection:** list the pairs where both tasks are eligible, in an order shuffled with a seed
  committed in advance. Take the first 30. Later eligible pairs are replacements, in order (§5.1).
* If fewer than 30 pairs are eligible, write new candidate pairs, pilot only those, and apply the same
  rules. The criteria are not loosened. If 30 still cannot be reached, run with the number available
  and report the reduced power.
* Because B tasks are selected on their pilot C0 rate, the final C0 rate will regress toward the
  extremes. That affects all four conditions alike, because they are compared on the same pairs.

## 7. Analysis: by pair, written before any data

* For pair i and condition c, let p_ic be the number of passes out of 5.
* **Primary contrast:** d_i = p_i,C1 − p_i,C0, for each of the 30 pairs.
  - Report the mean of d_i with a 95% CI from a bootstrap over pairs (10,000 resamples, seed fixed).
  - Report the Wilcoxon signed-rank test, two-sided.
  - Report the count of pairs better, worse and tied.
* **Secondary contrasts**, reported the same way and labelled secondary:
  - C1 − C2: is the help specific to the lesson's content, or would any lesson do?
  - C3 − C0: can a good lesson help at all on this task set and model? This is the positive control.
  - C1 − C3.
  - The same contrasts on the secondary outcomes.
* No pair is removed after the final runs begin. A run with an infrastructure failure that cannot be
  rerun is counted as a fail. The number is reported.

### 7.1 Results and what they would show

The smallest effect worth having is **+0.10** (10 percentage points of final pass rate), fixed now.

| result | conclusion |
|---|---|
| C3 − C0: lower CI bound ≤ 0 | **Uninformative.** Even a person's lesson does not help, so the task set or model cannot show a memory effect. No claim about Hydrameda's memory is made either way. |
| C3 − C0 > 0 (lower bound > 0) **and** C1 − C0: upper CI bound < +0.10 | **Hydrameda's memory does not help meaningfully.** Good lessons can help here, but Hydrameda's lessons do not. |
| C1 − C0 > 0, but C1 − C2: lower CI bound ≤ 0 | **Not shown to be memory.** Any lesson text helps about as much, so the gain is not from what Hydrameda learned. Counts as "memory does not help". |
| C1 − C0: upper CI bound < 0 | **Hydrameda's memory hurts.** |
| C1 − C0 and C1 − C2: both lower CI bounds > 0 | **Hydrameda's memory helps**, and the effect is specific to its content. Size reported against C3. |
| anything else | **Inconclusive**, reported as such. |

**Power, stated in advance.** With 5 attempts per cell, the standard deviation of each pair's
difference is about 0.3, so the mean over 30 pairs has a standard error of roughly 0.06, and the CI
half-width is about ±0.11. Using the same seed across conditions should reduce that. The experiment can
detect an effect of about 15–20 points. To conclude "does not help meaningfully" (upper bound < 0.10),
the observed mean has to be close to zero or below. A small real effect of under 10 points cannot be
told apart from none.

## 8. Limitations

* One model, and Python functions only. Results do not carry over to other models or to tasks that
  span a whole repository.
* The lesson is injected, not retrieved. A positive result here is an upper bound on what the current
  pipeline delivers: §2 shows retrieval reaches the right lesson about a third of the time.
* The lesson reaches only the architect prompt (§1.4). A null result may come from where the lesson is
  placed, not from its content. C3 uses the same placement, so it measures this too.
* The C3 lessons come from one person. Their quality is a property of that person.

## 9. Fixes needed before the pilot (listed, not made)

Without F1, F2 and F8–F10 the experiment cannot run: C1 would be empty or a fixed template, and C0
would not be clean.

| id | fix | where | why it blocks |
|---|---|---|---|
| F1 | Write a real lesson from a repaired run: the failure category, the failing tests and diagnostic of each failed attempt, and what the repair changed, stated in general terms with no code (LearningPolicy still applies). Today only 4 fixed templates exist. | `experience_extractor.py:24-189`; new repair-history field in state (error analyser `graph.py:1364-1413`, repair agent `graph.py:1416`) | Without it, C1 is nothing (logic bugs) or a fixed template unrelated to the bug (§1.6). |
| F2 | Stamp the outcome from how the task ended, with a distinct value for repaired-then-passed. Trust such a lesson only when the final code passed and the run was consolidated. | `experience_extractor.py:48, 88, 124, 162`; `models.py:35-42`; `experience_retriever.py:22-24` | Today every lesson from a failure is untrusted and never retrieved (0/40 in §2). |
| F3 | A task that failed semantic compliance must not count as verified. Template 1 must not stamp success on a failed task. | `skill_extractor.py:33`; `graph.py:1313, 1343-1347`; `experience_extractor.py:48` | Wrong trust labels would decide what reaches C1. |
| F4 | Clear or version `error_analysis` on a pass, and keep an explicit per-attempt history instead of reading leftovers. | `graph.py:1316-1318, 1411`; `experience_extractor.py:79, 153` | Today extraction depends by accident on whatever state the last failure left behind. |
| F5 | Make record IDs unique, using the full task id plus a content hash. | `experience_extractor.py:52, 92, 128, 166`; `skill_extractor.py:49, 87, 118` | Pairs named `mem-pair-…` would overwrite each other's lessons. |
| F6 | Build retrieval keywords after `spec_analyzer`, or move the node, so the documented 15-keyword path is the one used. | `graph.py:537-540, 616, 1984-1986` | Not a blocker for the injected design, but the code does not do what it says. |
| F7 | Matching: whole-word matching with stop words removed, a minimum relevance before a lesson is shown, no automatic filling of both slots, and curated seeds not favoured by their confidence. | `knowledge_store.py:136-138`; `experience_retriever.py:27-29, 94-116`; `relevance_filter.py:100-114` | Not a blocker for this design (§4.2). Needed before any retrieval arm: today the right lesson reaches 13/40 prompts and a wrong one 37/40. |
| F8 | Store isolation: a store path per run (`HYDRAMEDA_EXPERIENCE_STORE` exists), a no-write mode for evaluation runs, an option to leave out the curated seeds, and an atomic save that reports errors. | `knowledge_store.py:34-44, 59-72`; `graph.py:1882-1886` | Final runs would write lessons that later attempts read, and the seeds leak into C0 (14/40 in §2). |
| F9 | Vault isolation: per-run `OBSIDIAN_VAULT_PATH`, and a LanceDB directory that does not depend only on `HYDRAMEDA_ROOT`, or a switch to turn vault retrieval off. | `graph.py:596, 1809-1832`; `preprocessor.py:13-16, 109-112, 154-161` | Task A's spec and report could reach B in every condition. |
| F10 | An injection hook: put a fixed lesson file into CATEGORY 4 in place of retrieval, with identical formatting and a neutral provenance line for all conditions. | `graph.py:616-620, 685-692`; `models.py:154-169` | Needed to run C0–C3 at all. Also needed so the provenance line ("Source Task …, Outcome …") does not reveal the condition. |
| F11 | Save the files from the first generation, before any repair, beside the final files. | `graph.py` code_builder (`:1151`) and repair_agent (`:1416`) | Needed for the secondary outcome "passes before repair". |
| F12 | Decay: freeze or switch off confidence decay for evaluation runs. | `models.py:99-108`; `knowledge_store.py:125-127` | Matters only if lessons go through the store. Prevents a frozen lesson from fading during a long run. |
| F13 | Move the import at `experience_retriever.py:30` above the code. | `experience_retriever.py:30` | Cosmetic (ruff E402). |

When the fixes are in, an amendment to this file records:

* the frozen commit;
* the model digest and generation settings;
* the seed function H and the committed seeds;
* the derangement π.

All of this is recorded before the first pilot call.
