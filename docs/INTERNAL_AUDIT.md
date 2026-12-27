# Hydrameda internal audit against the external research study

Date: 2026-12-28. Audited at `exp/self-test-acceptance` `e17a4f3` and `origin/main` `b27f9da`.
Read-only: no code changed, no model calls, no downloads. Uncommitted.

**Evidence rule.** Only code (file:line), test output run during this audit, saved data and git history
count. The README, docs, comments and earlier reports are not used as proof.

**Statuses.** WORKING = exists, used in the real flow, and a test proves it. PARTIAL = exists but
incomplete, unused, or untested. MISSING = not in the repo. FALSE = the claim contradicts code or
data. UNKNOWN = could not be verified.

**Branches.** Product code is identical on both branches: `git diff origin/main HEAD` touches 12 files,
all under `evaluation/self_test/`, `benchmarks/self_test/`, `tests/test_self_test.py` and
`docs/SELF_TEST_*`. Only the exp branch has the second exploratory pass (`69ba89c`, `6d8005e`):
assert-vs-own-solution, filtered suites, thresholds, sensitivity, clustering, labelling sheet.
`main` has the self-test study up to `67a109a` (merged via PR #6). Everything below applies to both
branches unless stated.

**Tests run during this audit.**

| Command | Result |
|---|---|
| `pytest -q` (full suite, exp `e17a4f3`) | 521 passed, 1 warning, 180 s |
| `pytest tests/test_hydra_router.py` | 22 passed |
| `pytest` bridge, n8n, OpenCode, integrations, security-boundaries, import-shadowing files | 174 passed (bwrap is available locally, so the 26 CI-skipped bwrap tests ran) |
| `pytest` graph, governance, phase13, experience-engine, phase11, code-engine files | 87 passed |
| `mypy .` / `ruff check .` | no issues / all passed |
| CI on PR #7 head `2e07dd7` (run 52170982967) | pytest 492 passed, 27 skipped; mypy and ruff pass |

---

## Part 1: Components

### 1. Tree-sitter AST skeletonizer, Hot/Warm/Cold tiers, Merkle-hash cache

| Item | Status | Evidence | Runs by default |
|---|---|---|---|
| Tree-sitter skeleton | **PARTIAL** | `langgraph_engine/preprocessor.py` `extract_ast_skeleton`: walks every `*.py`, keeps top-level imports, class headers, method and function signatures, then cuts the joined text at `max_chars=5000` (`return "\n".join(lines)[:max_chars]`). Called in the analyzer node (`langgraph_engine/graph.py:496`) and injected into the architect prompt (`graph.py:694`, `:709`). Second mapper `code_engine/repository_mapper.py` (Tree-sitter optional, `:21-24`; `get_compressed_skeleton` `:149`) feeds file selection (`graph.py:516-524`). Test: `tests/test_integrations.py:17` (ignores hidden dirs and virtualenvs only). | Yes |
| Hot/Warm/Cold tiers | **MISSING** | `git grep -i -E "\b(hot|warm|cold)\b"` over all non-doc code: no hits. The skeleton is one tier, truncated by character count. | n/a |
| Merkle-hash cache / `ast_cache.db` | **MISSING** | `git grep -i "merkle\|ast_cache"`: no hits in code. `~/.hydrameda` does not exist. The skeleton is recomputed on every task. | n/a |

No test measures what the skeleton keeps or drops, or its token size.

### 2. LangGraph pipeline, repair loop, approval gates

**Real nodes and order** (`graph.py:1951-2030`). There are 15 nodes, not 4:

`intent_compiler → rag_retriever → spec_analyzer → architect → spec_validator →`
(`prompt_optimizer` | back to `architect` | `approval_gate` | `consolidator`) `→ approval_gate → task_router →`
`worktree_builder → code_builder → sandbox_verifier →` (`consolidator` | `error_analyzer → repair_agent → sandbox_verifier`)
`→ consolidator → experience_extractor → END`.

| Item | Status | Evidence | Default |
|---|---|---|---|
| LangGraph as orchestrator | **WORKING** | `StateGraph` built at `graph.py:1951-2030`; SQLite checkpointer path `graph.py` `default_state_db_path`. Tests: `tests/test_graph.py`, `tests/test_phase13_end_to_end_acceptance.py` (87 passed in the group run). | Yes |
| Repair loop, max 3 | **WORKING** | `route_after_verifier`: success only if `status == "PASSED"` and `verifier_exit_code == 0`; else `error_analyzer` while `repair_count < 3`; else `FAILED → consolidator`. Loop edges `graph.py:2025-2026`. | Yes |
| Specification approval gate | **WORKING**, with an operator bypass | `node_approval_gate`: fails closed on missing or failed audit (`graph.py:994-1004`); `interrupt()` at `graph.py:978` and `:1045`. Bypass: `auto_approve` plus a policy in `ALLOWED_TRUSTED_POLICIES` (`graph.py:1013-1024`). | Interactive by default (`auto_approve = False`, `graph.py:2157`) |
| Consolidation approval gate | **WORKING**, with the same bypass | `node_consolidator`: requires tech pass and a semantic verdict of `PASSED` or `WARNING` (`graph.py:1586-1589`); interrupt at `graph.py:1611`; stale manifest hash re-prompts (`:1597-1598`); payload without an explicit hash is rejected (`:1655-1657`). Trusted-policy auto-approval at `graph.py:1660-1672`. | Interactive by default |

**Risk.** `backlog_runner.sh:48` runs `--auto-approve --trusted-policy batch_backlog`. That approves *both*
gates, including consolidation, with no human. It is an operator choice, not a model-reachable path. The
CLI enables it only with `--auto-approve` and an allowed policy (`graph.py:2156-2162`). The benchmark
driver uses `eval_harness` but sets `require_consolidation_approval=True`
(`evaluation/bench_driver.py:120-122`), so it stops at the consolidation gate.

### 3. Git worktree isolation and the Docker sandbox

| Item | Status | Evidence | Default |
|---|---|---|---|
| Git worktree per task | **WORKING** | `preprocessor.py` `create_isolated_worktree`: task-ID allowlist, containment under `WORKTREES_DIR`, refuses collisions (`FileExistsError`), branch `hydrameda/<id>`. Tests in `tests/test_security_boundaries.py`, `tests/test_phase0_phase1_hardening.py`. | Yes |
| `--network none` | **WORKING** | `verification_engine/sandbox_runner.py:62` default `network = "none"`; passed at `:200`. | Yes |
| Container user | **WORKING** | `sandbox_runner.py:61` `user = "10001:10001"`, passed at `:205`; `Dockerfile.verifier:13,20` creates and switches to UID 10001. Plus `--cap-drop ALL`, `--read-only`, `no-new-privileges`, pids and memory limits (`:201-206`). | Yes |
| Rootless Docker | **FALSE** as a claim | `docker info` security options are `seccomp, cgroupns` with no `rootless`; the endpoint is `unix:///var/run/docker.sock` (system daemon). The code says so: `sandbox_runner.py:54-56`, `:112-113`, and it reports `host_daemon_rootless` at `:465-481`. The study's "rootless container" is wrong for this machine. | n/a |

### 4. Ruff, Mypy, Bandit, Pytest: block or warn?

All four **block**. `_build_report` passes only with 0 failed and 0 skipped checks
(`verification_engine/pipeline.py`, `is_passed = (len(failed_checks) == 0 and len(skipped_checks) == 0 ...)`).
With `fail_fast` each failure returns at once (`pipeline.py:146-147`, `:154-155`, `:180-181`, `:192-193`). But each tool is configured narrowly:

| Tool | Status | What actually runs (`pipeline.py`) | Gaps |
|---|---|---|---|
| Ruff | **WORKING** (narrow) | `ruff check --select E9,F63,F7,F82` (`:144`): syntax errors and undefined names only | No style, no security rules |
| Mypy | **WORKING** (lenient) | `mypy --ignore-missing-imports` (`:152`), not `--strict` | Untyped code passes |
| Bandit | **WORKING** (partial) | `bandit -q <non-test files> -s B101,B105,B106,B107` (`:175`). Test files are not scanned (`:158-171`). Bandit missing → exit 1 (blocks). | 4 rules skipped; test files exempt |
| Pytest | **WORKING** | `pytest -v --tb=short <test files>` (`:190`) | A suite where every test is skipped exits 0 and counts as a pass (pytest behaviour; no check in the repo) |

Tool versions differ between host and sandbox: the image pins `ruff==0.8.4`, `mypy==1.14.0`,
`bandit==1.8.0`, `pytest==8.3.4` (`Dockerfile.verifier:4-9`); the host has `ruff==0.17.3`,
`mypy==2.4.1`, `bandit==1.9.4`, `pytest==9.2.0` (`requirements.txt`).

### 5. Obsidian/LanceDB memory: written and read back?

| Store | Written | Read back into later prompts | Status |
|---|---|---|---|
| Obsidian vault plus LanceDB `obsidian_notes` | Yes. The spec is written to `Specs/<task>.md` before approval (`graph.py:723-727`). A task report is written to `Lessons-Learned/<task>-report.md` for **every** task, failed ones included, then the vault is re-synced (`graph.py:1800-1817`). | Yes. `node_rag_retriever` queries top 3 (`graph.py:589-596`); the result enters the architect prompt (`graph.py:686`, `:708`). | **PARTIAL** |
| KnowledgeStore (JSON skills and lessons) | Yes, after `LearningPolicy` validation (`graph.py:1867-1871`, `experience_engine/knowledge_store.py:59-74`) | Yes. `ExperienceRetriever` (`graph.py:607-613`) → `ContextFirewall.assemble_architect_prompt_context` (`graph.py:679-687`) | **PARTIAL** |

Why PARTIAL:

* No test writes memory in task 1 and proves that task 2's prompt contains it. `tests/conftest.py:75`
  turns `sync_vault` into a no-op in every test. Retrieval is unit-tested in isolation
  (`tests/test_phase11_regression.py:129-151`, `tests/test_experience_engine.py:206`).
* **Trust problem.** Unapproved specs and reports of failed tasks go into the same vault that later
  prompts read from. They are not routed through SafeConsolidator or any verification. This conflicts
  with "unverified outputs cannot be promoted into trusted knowledge".

### 6. The `:4000` gateway and Cerebras → Groq failover

| Item | Status | Evidence |
|---|---|---|
| Pipeline uses `:4000` | **FALSE** | The pipeline calls `litellm.completion` in-process through `HydraRouter` (`hydra_router/router.py:145`). It does not go through the proxy. `:4000` is the `hydrameda-litellm` container (`docker-compose.yml:3-16`, running per `docker ps`), used by external clients. |
| "Token-optimizing gateway" | **PARTIAL** | A separate FastAPI app, `langgraph_engine/hydrameda_openai_gateway.py`, defaults to **port 4001** (`:148-149`), not 4000. Its "compression" (`compress_cursor_prompt`, `:36-47`) collapses blank lines, strips `#-----` banner lines and trims trailing spaces. There is no AST-aware compression. Only its token check is tested (`tests/test_integrations.py:34`). |
| Gateway auth | **PARTIAL** (risk) | `MASTER_KEY = env.get("LITELLM_MASTER_KEY", "sk-hydrameda-local-key")` (`:21`): a public default key when the variable is unset. Binds to 127.0.0.1 by default (`:148`). |
| Failover in the pipeline | **WORKING** (mocked only) | `HydraRouter` tries each model in the role's chain (`router.py:118-...`). Chains alternate Cerebras and Groq by role (`hydra_router/registry.py:149-189`). Tests: `tests/test_hydra_router.py:188` (provider failure), `:228` (rate limit and timeout), `:468`, `:504` (22 passed). |
| Failover against live providers | **UNKNOWN** | Never observed. Every Cerebras call in the saved data is HTTP 402 (`benchmarks/pilot/2026-12-26/probe.json`, `.../local-attempt1/cerebras-probe/probe.json`). The Nov 4 run did not record which provider served each call. |
| LiteLLM proxy failover | **UNKNOWN** | `litellm/litellm_config.yaml:108-112` sets retries and a 5 s cooldown under `simple-shuffle`. No test exercises it. |

### 7. MCP server, Hermes bridge, n8n workflow, OpenCode adapter

| Component | Status | Evidence | Default |
|---|---|---|---|
| MCP server | **WORKING** | `mcp_server/server.py`. The default profile `coding_agent` (`:48-49`) removes `trigger_autonomous_build`, `approve_task` and `merge_verified_worktree` (`:41-45`). `approve_task` needs an explicit manifest hash (`:229-256`). Repo allowlist fails closed to `HYDRAMEDA_ROOT` (`:51-58`). Tests in `tests/test_security_boundaries.py`, `tests/test_integrations.py`. | Restricted profile |
| Hermes bridge | **WORKING** in code; **not running** now | `langgraph_engine/hermes_bridge.py`: token required, 503 if unset (`:5-6`, `:61-64`, `hmac.compare_digest`), JSON only, 64 KiB cap (`:38`), loopback default, refuses wildcard binds (`:10-13`, `:69`, `:121`), Host-header check (`:93`). Tests: `tests/test_bridge_networking.py` (in the 174 passed). Live: nothing listens on `:5679` (`ss -ltn`). | Loopback |
| n8n workflow | **PARTIAL** | `n8n_hydrameda_workflow.json`, with header auth tested in `tests/test_n8n_webhook_auth.py`. Live: `n8n list:workflow --active=true` shows `hydramedaStage5Loop` active, but the bridge it calls is down. An end-to-end n8n → bridge call has never succeeded. | Active, but its downstream is down |
| OpenCode adapter | **PARTIAL** (opt-in) | Off unless `HYDRAMEDA_CODER_BACKEND=opencode` (`graph.py:157-171`). 26 tests pass locally with bwrap but are skipped in CI (no bwrap). Never run with a real model. | Off |

### 8. Can generated code weaken a check?

| Mechanism | Blocked? | Evidence |
|---|---|---|
| Config files (`pytest.ini`, `pyproject.toml`, `setup.cfg`, `mypy.ini`, `ruff.toml`, `.bandit`, `conftest.py`, `sitecustomize.py`, `*.pth`, `.hydrameda_verification.json`) | **Yes** | `code_engine/patch_validator.py:35-41` (`HARNESS_CONTROL_FILES`, `HARNESS_CONTROL_SUFFIXES`); tests in `tests/test_security_boundaries.py` |
| Shadowing real packages (e.g. `flask/__init__.py`) | **Yes** | `code_engine/import_shadowing.py`, also re-checked in the pipeline before any code runs (`pipeline.py:100-115`); `tests/test_import_shadowing.py` |
| `# nosec` | **No** | No check anywhere in `code_engine/`, `verification_engine/`, `intent_engine/` or `specification_auditor/` (`git grep -i nosec`). Bandit honours `# nosec` by default (tool behaviour, not tested here). |
| `# noqa` | **No** | Same grep. Ruff honours it. |
| `# type: ignore`, `# mypy: ignore-errors` | **No** | Same grep. Mypy honours them. |
| `pytest.skip`, `@pytest.mark.skip`, `xfail`, `importorskip` | **No** | No content check. An all-skipped suite exits 0. |
| Early exit (`sys.exit(0)`, `os._exit`) in tests | **UNKNOWN** | No such check in the validators. Whether pytest's exit code survives it was not tested in this audit. |

Verdict: **PARTIAL**. Generated code cannot change the tool configuration, but it can turn off
individual findings with inline comments, and it can skip its own tests.

---

## Part 2: Research claims

| Claim | Status | Evidence |
|---|---|---|
| 36.7% → 86.7% | **FALSE** as a benchmark result | `benchmarks/archive/benchmark_results_1794493549.json`: 11/30 at attempt 1, 26/30 by attempt 3 (recounted here). (a) A pass was decided by grepping the child's stdout for `status: PASSED` or a commit message (`git show ec74b76:evaluate_benchmark.py:183-185`). (b) All 10 HumanEval prompts contain the official `def check(` and `assert candidate` lines (checked in `benchmarks/combined_research_30.jsonl`), so the official tests leaked. (c) SecurityEval has no correctness oracle. (d) The 10 "RepoBench" tasks are custom (`task_id` prefix `repo`), with only the model's own tests. The offline re-score finds 10/10 official PASS for HumanEval, but that measures nothing given the leak (`benchmarks/rescore/2026-12-26/rescore_results.json`). |
| 55–70% token reduction | **MISSING** | No measurement, script or saved data. No Hot/Warm/Cold tiers exist (Part 1 §1). The only "compressor" is whitespace and banner stripping (`hydrameda_openai_gateway.py:36-47`), and it is not in the pipeline. |
| Memory prevents repeat bugs | **MISSING** (no evidence) | No experiment and no cross-task test (Part 1 §5). |
| Repair improves correctness | **UNKNOWN** | The only data is the leaked, self-verified Nov 4 run: 15 tasks passed after 1–3 repairs. HumanEval needed 1 repair in 10. Nothing measures it against an independent oracle or a compute-matched baseline. The pilot runner has a baseline mode (`evaluation/bench_driver.py:168`), but no paired run has completed. |
| Runs on consumer hardware without cloud | **FALSE** for the reported results; **PARTIAL** for infrastructure | The Nov 4 run was configured for cloud `gpt-oss-120b` on Groq and Cerebras (`git show ec74b76:litellm/litellm_config.yaml`). The local 3B model never reached a scored Hydrameda verdict on HumanEval/19: INFRA_ERROR after 1,348 s and 8,224 s (`benchmarks/pilot/2026-12-27-local-attempt{1,2}/results.jsonl`). The control plane, sandbox and stores do run locally on this laptop (12 threads, 23 GiB RAM, Intel UHD iGPU, no discrete GPU). |
| RepoBench | **FALSE** | The 10 tasks are custom (`combined_research_30.jsonl`, category `repo`), graded only by the model's own tests. They are not the published RepoBench. |
| Security improvement | **UNKNOWN** | SecurityEval was scored only by Bandit, which is also inside the loop. 8/10 have 0 Bandit findings, and 1 of those 8 shadows `flask` (`rescore/2026-12-26/README.md`). There is no CodeQL scan and no exploit tests. `# nosec` is not blocked (Part 1 §8). |

---

## Part 3: Experiments done

| Run | Date | Model | Tasks | Commit | Result | Data | Validity |
|---|---|---|---|---|---|---|---|
| 30-task combined | 2026-11-04 10:21 | cloud `gpt-oss-120b` (Groq/Cerebras per config; provider per call **not recorded**) | 10 HumanEval, 10 SecurityEval, 10 custom repo | **Not recorded**; closest is `ec74b76` (committed 8 min after the timestamp) | 11/30 attempt 1, 26/30 by attempt 3 (self-verified) | `benchmarks/archive/benchmark_results_1794493549.json`; code on `hydrameda/<task_id>` branches | **INVALID** (leaked tests, stdout-grep pass rule, no oracle for 20/30) |
| Mini run | 2026-11-12 19:55–19:59 | router aliases `hybrid-architect`, `hybrid-coder`, `hybrid-coder-cerebras` (`summary.environment.models`); actual provider per call UNKNOWN | 5 (incl. 2 HumanEval, paraphrased) | `3a758d6` (`benchmarks/benchmark_results.json` → `summary.environment.git_commit`) | 2/5 attempt 1; HumanEval: 1 graded, official PASS, 1 missing code | `benchmarks/benchmark_results.json`, `benchmarks/archive/*1794493{591,638,696,742}.json` | **INCOMPLETE** (n=1 graded) |
| Offline re-score | 2026-12-26 16:40 | none (no model calls) | the two runs above | `308217e` | 164/164 canonical solutions PASS through the scorer; see the rows above | `benchmarks/rescore/2026-12-26/` | **VALID** as a scorer check. Its HumanEval 10/10 is uninformative because of the leak. |
| Cerebras probe 1 | 2026-12-26 15:00 | `cerebras/gpt-oss-120b` | 0 (probe) | `bbfaf9d` | HTTP 402 billing; $0 spent | `benchmarks/pilot/2026-12-26/` | **INCOMPLETE** (no task ran) |
| Cerebras probe 2 | 2026-12-27 | `cerebras/gpt-oss-120b` | 0 (probe) | `330668b` | HTTP 402 billing; $0 | `benchmarks/pilot/2026-12-27-local-attempt1/cerebras-probe/` | **INCOMPLETE** |
| 3B HumanEval/19, attempt 1 | 2026-12-26 20:15 (manifest UTC) | `ollama_chat/qwen2.5-coder-3b-32k` | 1 | `330668b` | Hydrameda INFRA_ERROR at 1,348 s; baseline FAIL (HE and HE+) at 28 s | `benchmarks/pilot/2026-12-27-local-attempt1/` | **INCOMPLETE** |
| 3B HumanEval/19, attempt 2 | 2026-12-27 08:10 | same | 1 | `04719d0` | Hydrameda INFRA_ERROR at 8,224 s (2 output-truncated calls); baseline FAIL at 45 s. An earlier attempt-2 run was cut off by a power-off (`interrupted-poweroff/`). | `benchmarks/pilot/2026-12-27-local-attempt2/` | **INCOMPLETE** |
| Self-test acceptance, round 1 | 2026-12-27 19:19 (+0530) | `qwen2.5-coder:3b` via local Ollama; temp 0.7, num_ctx 4096, num_predict 1024 | 163 HumanEval (excl. /32) × solution + tests A + tests B | protocol `8dd8917`, code `1c916e9` (manifest `code.commit`, clean), amendment `8a1d68e` | Wrong-solution acceptance A 5/35, B 3/35; correct-solution rejection A 89/127, B 84/128 | `benchmarks/self_test/run1-round1/`, `.../run1-round1-asserts/` | **VALID** for its question (1 round of 3 planned; the amendment was committed before rates were seen). It does not measure the Hydrameda pipeline. |

---

## Part 4: The study's action plan

### Tier 1

| # | Item | Status | Reason |
|---|---|---|---|
| 1 | Audit and freeze artifacts, JSONL transcripts, release tag | **PARTLY DONE** | This audit exists. No release tag (`git tag -l` is empty), no LICENSE. The 30-task run has no transcripts beyond the summary JSON and task branches. The new runner saves per-call JSONL (`benchmarks/pilot/*/…-calls.jsonl`). |
| 2 | Compute-matched i.i.d. Pass@3 baseline | **PARTLY DONE** | A one-shot baseline mode exists (`evaluation/bench_driver.py:168`) and ran on 1 task. There is no i.i.d. Pass@3 and no completed paired run. |
| 3 | Fix RepoBench | **PARTLY DONE** | Renamed in the README to "custom repo tasks" (`README.md:28`). No REPOCOD or SWE-bench subset. The tasks still have no independent tests. |
| 4 | Decouple security evaluation from Bandit; block `# nosec`/`# noqa`/`# type: ignore` | **NOT DONE** | No CodeQL, no exploit tests, no suppression-comment check (Part 1 §8). |
| 5 | Cost Per Solve and edit-anchor fidelity | **PARTLY DONE** | The runner records actual tokens, cost and time per call (`evaluation/bench_meter.py`). No CPS computed: no completed run. Edit anchors don't apply, because the pipeline writes whole files rather than patches. |

### Tier 2

| # | Item | Status | Reason |
|---|---|---|---|
| 1 | Expand N or use paired continuous tests | **NOT DONE** | No completed pipeline run of any size. The self-test study has n=163, but it is a different question. |
| 2 | Cross-session recurrence experiment for memory | **NOT DONE** | No experiment and no round-trip test (Part 1 §5). |
| 3 | Related work and hardware framing | **PARTLY DONE** | Hardware: the README withdrew the headline (`README.md:20`). Related work: placeholders only (`docs/SELF_TEST_REPORT.md`). |

### Where the study is wrong about this repo

1. It treats 36.7% → 86.7% as a valid result and computes McNemar on it. It is not valid (Part 2).
2. "4-node LangGraph verifier": the graph has 15 nodes (Part 1 §2).
3. "Rootless container": the daemon is not rootless. The container runs as non-root UID 10001 (Part 1 §3).
4. "Merkle-hashed `ast_cache.db`", "3-tier Hot/Warm/Cold", "55–70% Warm reduction": none exist (Part 1 §1).
5. "`:4000` FastAPI SSE proxy" in the pipeline: `:4000` is a stock LiteLLM container, the custom
   FastAPI gateway defaults to `:4001`, and the pipeline uses neither (Part 1 §6).
6. "Bandit both inside the loop and as the RQ3 oracle": correct. And `# nosec` is not blocked.
7. "Edit-anchor corruption" risk: mostly not applicable, since code is written as whole files.
8. Failover "absorbs Cerebras 429s": never observed live. The account returns 402.

---

## Part 5: Paper readiness

### What we can claim today, with evidence

1. A LangGraph pipeline with two fail-closed human gates, a bounded repair loop and SQLite checkpoints
   (`graph.py:1951-2030`, `route_after_verifier`; tests pass).
2. A hardened verification sandbox: `--network none`, UID 10001, cap-drop ALL, read-only root, and
   harness-control and shadow-package rejection (`sandbox_runner.py:61-62,200-206`;
   `patch_validator.py:35-41`; `pipeline.py:100-115`). The daemon is not rootless.
3. A leak-free benchmark runner design with a spending cap, a structured verdict before approval, and
   an INFRA_ERROR class (`evaluation/bench_run.py`, `bench_driver.py`, `bench_meter.py`; tests in
   `tests/test_bench_runner.py`), but with no completed run.
4. Self-test study (qwen2.5-coder:3b, HumanEval, 1 round): the model's own tests reject most correct
   solutions (A 89/127, B 84/128) and accept few wrong ones (A 5/35, B 3/35). Rejection is mostly
   caused by wrong asserts: 110 of 163 suites fail the reference solution, in each of A and B
   (`benchmarks/self_test/`).

### What we must not claim

* 36.7% → 86.7%, or any Hydrameda pass rate.
* Any token reduction figure, and any Hot/Warm/Cold or Merkle caching.
* That memory prevents repeat bugs.
* That repair improves correctness.
* That results ran on consumer hardware without cloud.
* RepoBench results.
* Security improvement.
* A rootless sandbox.
* Live provider failover.

### The 5 biggest gaps, in order of importance

| # | Gap | What fixes it | Free? | Needs |
|---|---|---|---|---|
| 1 | No valid end-to-end result for the pipeline | One leak-free paired run (Hydrameda vs one-shot baseline, plus i.i.d. Pass@3) on HumanEval/HumanEval+ with the existing runner | No | Cloud credit (estimate ≈ $3 typical, $9.20 worst case for 164 tasks, from earlier token counts), or a 7B+ local model, which is likely too slow on this laptop given 2.3 h for one 3B task |
| 2 | Suppression comments and skipped tests are not blocked | A content check in `PatchValidator` and `pipeline.py` rejecting `# nosec`, `# noqa`, `# type: ignore`, `mypy: ignore-errors`, `pytest.skip`/`xfail`, plus a "≥1 test actually ran" check | Yes | Laptop only |
| 3 | Unverified content enters memory | Write specs and reports only after verification or approval, or tag them untrusted and filter at retrieval, plus a cross-task round-trip test | Yes (code); a recurrence experiment needs model calls | Laptop for the code; cloud or 7B for the experiment |
| 4 | Contribution claims with no code (tiers, Merkle cache, token reduction) | Either build them and measure token counts on fixed prompts (no model calls needed for counting), or drop them from the paper | Yes | Laptop only |
| 5 | Security evaluation has no independent oracle | Offline CodeQL or Semgrep plus exploit tests on saved SecurityEval outputs | Yes, but needs a CodeQL download (needs your approval) | Laptop only |

### Repo basics

| Item | Status | Evidence |
|---|---|---|
| LICENSE | **MISSING** | No `LICENSE*` file; `gh repo view` shows `licenseInfo: null`. The repo is PUBLIC. |
| Pinned dependencies | **PARTIAL** | `requirements.txt`: 20 of 21 pinned with `==`; `edge-tts` unpinned. `docker-compose.yml:3,25` uses `litellm:main-latest` and `n8n:latest`. `Dockerfile.verifier:1` uses a tag, not a digest. No lock file, no `pyproject.toml`. |
| Reproduction steps | **PARTIAL** | The README has a "Quick Start CLI Commands" section (`README.md:35`). The self-test study has rebuild commands (`evaluation/self_test/report.py`). There is no single end-to-end reproduce script. |
| Release tag | **MISSING** | `git tag -l` is empty; `latestRelease: null`. |
| Python version | **PARTIAL** | The venv is Python 3.12.16, the system is 3.14.10, and no version is declared in the repo. |
