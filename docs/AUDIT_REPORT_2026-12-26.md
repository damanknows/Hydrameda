# Hydrameda Implementation Audit — 2026-12-26

Branch `fix/security-and-reliability-remediation` @ `9b38487`, plus the uncommitted remediation
work that was already in the tree (sandbox infra classification, MCP tool profiles, conftest rewrite).
I checked every finding below against the code, and against the live environment where one was
reachable. Assumptions are labeled as assumptions.

## Environment (verified)

| Item | Observed |
|---|---|
| Python venv | `.venv`, Python 3.12, `langgraph==1.2.18`, `langgraph-checkpoint-sqlite==3.1.2`, `mcp==2.3.0` |
| Docker | 29.10.2, daemon up, `hydrameda-verifier:latest` present |
| bwrap | `/usr/bin/bwrap` installed, **not referenced anywhere in code** |
| OpenCode | `opencode v2.5.1` installed (docs say v2.4.3) |
| LiteLLM proxy | container `hydrameda-litellm` healthy on `127.0.0.1:4000` |
| Ollama | `qwen2.5-coder-3b-64k` (parent `qwen2.5-coder:3b`, **native context 32768, `num_ctx 64000` forced**) |
| Hermes CLI | `~/.local/bin/hermes` present |
| Baseline tests | `237 passed, 7 failed` (all 7 failures: worktree collisions in the live `worktrees/` dir) |

## Component table

| Component | Current implementation | Status | Evidence | Main issue | Recommended action |
|---|---|---|---|---|---|
| LangGraph | 15-node `StateGraph`, `interrupt()`-based approval gates at the spec and consolidation stages, bounded repair loop (3) | Complete (core) | `langgraph_engine/graph.py:1884`, `tests/test_graph.py` | No competing orchestrator. Gaps: no CLI `resume`/`cancel` for crashed or abandoned threads; `semantic_compliance_status=None` treated as pass in consolidator | Fail closed on missing semantic status (done); add resume/cancel (P2) |
| State persistence | `SqliteSaver` on `state.db` (51 MB), per-call connection | Partial | `graph.py:1963` | Connections are never closed (MCP opens one per call); no retention or pruning; tests write branches/worktrees into the live repo | Test isolation (done); connection lifecycle and retention (P2) |
| OpenCode | MCP client only (`opencode.json` → `mcp_server/server.py`, `coding_agent` profile). `opencode mcp list` → `hydrameda connected` | Partial | `opencode.json`, `docs/OPENCODE_INTEGRATION.md` | No LangGraph → OpenCode execution adapter exists (the docs say so honestly). No provider block points OpenCode at LiteLLM `hydrameda-litellm/coder`. `$schema` points at `app.kilo.ai` | Build the adapter behind the existing verifier and consolidator (P1, not started) |
| LiteLLM | Proxy config maps roles to **Groq/Cerebras cloud** models only. HydraRouter calls the `litellm` **library in-process** straight to providers and **bypasses the proxy** | Partial / divergent | `litellm/litellm_config.yaml`, `hydra_router/router.py:121`, `hydra_router/registry.py` | No local model, no `coder` alias for `hydrameda-litellm/coder`, two gateway paths | Decide on one gateway path; add the local Ollama model only after an explicit decision (not changed: no silent model changes) |
| Hermes | `hermes_bridge.py` HTTP server on `127.0.0.1:5679`, spawns graph runs; Edge-TTS voice notes | Broken (security) | `langgraph_engine/hermes_bridge.py` | **Unauthenticated**. Accepts `text/plain` (any web page can trigger it cross-origin). **Arbitrary `repo_path`** → `mkdir` + `git init` anywhere. `hydrameda-voice` builds JSON with string interpolation (JSON injection) | Token auth, JSON-only, body limits, repo allowlist (done) |
| Figcraft | Not present | Missing | `grep -ri figcraft` → docs only | — | Out of scope until specified |
| Obsidian | LanceDB + FastEmbed RAG, reports written to `Lessons-Learned/`, full re-sync after every task | Partial | `preprocessor.py:82`, `graph.py:1751` | Vault content is injected into prompts unfiltered (prompt-injection surface, assumption: vault is user-trusted); **tests write into the real vault and LanceDB** | Test isolation (done); provenance tagging of vault context (P2) |
| bwrap | Not used. Isolation is Docker (`--network none --cap-drop ALL --read-only --user 10001 --pids-limit`) | Missing (Docker in its place) | `verification_engine/sandbox_runner.py` | Docker sandbox fails closed (infra failures → FAILED). The host daemon is root (documented). No bwrap path | Keep Docker as the single sandbox; add bwrap only as an explicit second backend if needed (P3) |
| VerificationPipeline | 8 checks (3 host AST-only, 4 in Docker, 1 dep scan). Skipped counts as failure | Partial (integrity holes) | `verification_engine/pipeline.py` | **LLM-chosen file names interpolated into the container shell** (`test_x.py; exit 0 #` forges a pass). **Agent may write `conftest.py`/`sitecustomize.py`/`pytest.ini`/`*.pth`** and control the test harness | Quote and allowlist targets, deny harness-control files at the patch boundary (done) |
| SafeConsolidator | Hash-bound approval, rollback on rejection, worktree commit, optional merge | Partial | `code_engine/governance.py:512` | `git add -A` commits **anything** in the worktree, not just the approved manifest. No check that disk content still equals the approved manifest (TOCTOU). Merge runs into whatever branch the main repo has checked out, even when it is **dirty** | Stage only manifest files after a content-hash check; refuse merge on a dirty main tree (done) |
| MCP server | 9 tools; `coding_agent` profile removes 3 | Partial (fail-open) | `mcp_server/server.py` | **Default profile `full`** exposes `approve_task` (agent self-approval) and `merge_verified_worktree(force=True)`. Empty `HYDRAMEDA_ALLOWED_REPOS` → any path allowed. If tool removal is unsupported → silently keeps all tools. Verification badge falls back to a **forgeable commit-message string**; `.hydrameda_verification.json` is writable by generated code | Default to `coding_agent`, fail closed on unknown profile or removal failure, default allowlist = `HYDRAMEDA_ROOT`, merge target must be inside the allowlist, drop the commit-message fallback (done) |
| Worktree provisioning | `git worktree add -B` per task | Broken (data loss) | `preprocessor.py:161` | Runs `git branch -D hydrameda/<task>` unconditionally, which **silently destroys unmerged commits** from an earlier task with the same ID | Refuse on an existing branch (done) |

## 1. Architectural integrity

LangGraph really is the only orchestrator. The other entry points (MCP `trigger_autonomous_build`,
Hermes bridge, n8n, CLI) all spawn `graph.py`, and none of them has its own loop. Approval works
through `interrupt()` plus `Command(resume=…)`, and auto-approval needs a named trusted policy at
both gates. The real divergences:

1. Model access has two paths. The in-process `litellm` library goes straight to cloud providers,
   while the LiteLLM proxy on `:4000` is used only by external clients.
2. The approval boundary can be crossed by an agent. With the default MCP profile, the MCP client
   (an LLM) can call `approve_task`.
3. The verification boundary trusts artifacts the agent controls: file names, harness config files,
   and the verification-record file.

## 2. Critical bugs and vulnerabilities (P0)

1. **Verification forgery through shell injection.** `pipeline.py` passed agent-chosen file names
   unquoted into `sh -c`.
2. **Test-harness takeover.** The agent can emit `conftest.py`, `sitecustomize.py`, `pytest.ini`,
   `*.pth` or `.hydrameda_verification.json`. None of these were protected.
3. **Agent self-approval and unverified merge through MCP.** Comes from the default `full` profile.
4. **Hermes bridge.** Unauthenticated, CSRF-reachable, arbitrary `repo_path`.
5. **Forgeable "verified" badge.** The commit-message fallback in `list_verified_worktrees` and
   `merge_verified_worktree`.

## 3. P1 core failures

1. `create_isolated_worktree` force-deletes existing task branches.
2. `SafeConsolidator` commits files outside the approved manifest (`git add -A`) without
   re-checking content hashes, and merges into a dirty main tree.
3. The test suite mutates the live repo (61 `hydrameda/*` branches, `worktrees/test-*`), the real
   Obsidian vault, LanceDB and `logs/experience_store.json`. It also fails on rerun (7 failures).
4. There is no LangGraph → OpenCode adapter. The intended coding backend is not wired in.

## 4. Missing functionality

OpenCode execution adapter, bwrap backend, Figcraft, a local model in LiteLLM, CLI `resume` and
`cancel`, checkpoint retention.

## 5. Redundancy and debt

* Duplicated `ALLOWED_TRUSTED_POLICIES` (×3) and prohibited-stub lists (×3) across `graph.py` and
  `governance.py`.
* `hydrameda_openai_gateway.py` (`:4001`) is a third model path next to the proxy and HydraRouter.
* `graph.py` is 2.2k lines. Code builder and repair agent duplicate the manifest/apply blocks.
* Root holds committed logs (`gateway.log`, `benchmark_rerun.log`, `hermes_bridge.log`).

## 6. Test coverage gaps

* No test covered shell metacharacters in target files, harness-control files, Hermes auth, MCP
  default profile, branch-collision safety, or consolidator staging scope.
* The full suite takes about 7.5 minutes, and most tests touch real Git and FastEmbed.

## 7. Environment blockers and constraints

* `qwen2.5-coder-3b-64k` runs `num_ctx 64000` on a model trained for 32K. Hermes's 64K requirement
  is met nominally, but quality beyond 32K is not established. This is an assumption, not measured.
* OpenCode is v2.5.1, not v2.4.3. The `mcp.servers` schema is confirmed working on v2.5.1.

## 8. Roadmap

* **P0 (this pass):** items 1–5 in section 2.
* **P1 status (corrected 2026-12-26, second pass):**

  | P1 item (section 3) | Status | Evidence |
  |---|---|---|
  | 1. Worktree provisioning force-deleted task branches | Fixed | `langgraph_engine/preprocessor.py:205-213`; `tests/test_security_boundaries.py::test_existing_task_branch_is_preserved` |
  | 2. SafeConsolidator scope / TOCTOU / dirty merge | Fixed | `code_engine/governance.py:518` (content re-check), `:666` (manifest-only staging), `:724` (dirty-tree refusal); three `test_consolidator_*` tests |
  | 3. Test suite mutating live state | Fixed in two passes. The first pass covered worktrees, branches, vault, LanceDB sync and the experience store, but **missed the default checkpoint DB**: `build_hydrameda_graph()` without a checkpointer opened live `state.db` (`tests/test_experience_extraction_and_graph.py:277`). It was opened only, never written (mtime unchanged since Nov 12). The second pass adds `HYDRAMEDA_STATE_DB` (`graph.py` `default_state_db_path`) and redirects it in `tests/conftest.py` | `tests/test_security_boundaries.py::test_default_checkpoint_db_is_isolated_in_tests` |
  | 4. No LangGraph → OpenCode adapter | **v1 implemented** (opt-in, code_builder only); live smoke test against local Ollama still pending | `code_engine/opencode_adapter.py`; plan: `docs/OPENCODE_ADAPTER_PLAN.md` §9 |

  Earlier wording ("3 of 4 P1 fixed") was right on the count but wrong on which three: item 3 was only partial until the second pass, and item 4 is still open.
* **P2:**
  * CLI `resume`/`cancel`
  * SQLite connection lifecycle and checkpoint retention
  * single model-gateway decision
  * vault-context provenance
  * dedupe the policy constants
* **P3:**
  * optional bwrap backend
  * split up `graph.py`
  * remove committed logs
