# Hydrameda Implementation Status

> Generated: 2026-11-07 (evening re-audit)  
> Evidence: live source under `/home/daman/hydrameda` plus installed `~/hydrameda/.venv` metadata  
> No new benchmark runs were performed

## Legend

| Symbol | Meaning |
|---|---|
| Implemented | Present in source and wired into a live path |
| Partial | Present but incomplete, incorrect, or weaker than docs/comments claim |
| Missing | Not in source |
| Stale | Exists but already applied or would clobber current files |
| Host-only | Works on this machine; not in the git tree |

---

## Core LangGraph 12-Node Engine (`langgraph_engine/graph.py`)

The orchestration engine was upgraded to a 12-node cyclic neuro-symbolic architecture with human governance and bounded repair loops.

| Node | Role | Status | Evidence / Notes |
|---|---|---|---|
| 1. `spec_analyzer` | Intent analysis & AST extraction | Implemented | `extract_ast_skeleton()`, structured `task_analysis` |
| 2. `rag_retriever` | Obsidian LanceDB vector retrieval | Implemented | `ObsidianRAG().query(user_prompt, top_k=3)` |
| 3. `architect` | Technical specification synthesis | Implemented | `call_llm("hybrid-architect", ...)`, `/Specs/{task_id}.md` |
| 4. `prompt_optimizer` | Epistemic guardrail injection | Implemented | Rules injection, type hints, stdlib constraints |
| 5. `approval_gate` | Human governance & review | Implemented | Resumable `interrupt()` + `Command(resume=...)`, `--auto-approve` bypass |
| 6. `task_router` | Execution & error router | Implemented | Routes to worktree or cancels gracefully on rejection/error |
| 7. `worktree_builder` | Isolated Git worktree provisioner | Implemented | `create_isolated_worktree(repo_path, task_id)` |
| 8. `code_builder` | Code & test generation | Implemented | `call_llm("hybrid-coder", ...)`, `heal_module_imports()` |
| 9. `sandbox_verifier` | Independent Deterministic Sandbox Verification | Implemented | `verification_engine.VerificationPipeline`: 8 checks (Syntax, AST, Import, Ruff, Mypy, Bandit, Pytest, Dependency Security); non-root container (UID 10001) on a root-owned dockerd, `--network none`, `--cap-drop ALL`, `--read-only`, tmpfs |
| 10. `error_analyzer` | Neuro-symbolic failure diagnosis | Implemented | Categorizes syntax, import, type, security, and assertion errors |
| 11. `repair_agent` | Targeted self-healing repair loop | Implemented | Max 3 repair attempts (`repair_count <= 3`), targeted prompt |
| 12. `consolidator` | Memory, Git commit, Obsidian report | Implemented | Commits on verified pass only; syncs LanceDB & vault |

---

## Model routing & Hydra Router (`hydra_router/`)

All LangGraph nodes and subsystem integrations route through the centralized `HydraRouter` powered by **LiteLLM**. Direct provider bypass calls in individual nodes have been eliminated.

| Feature | Status | Evidence |
|---|---|---|
| Centralized model registry | Implemented | `hydra_router.ModelRegistry`, dynamic role configuration |
| Role-based model selection | Implemented | All 6 roles: `planner`, `repository_analyzer`, `coder`, `repairer`, `verification_analyzer`, `reviewer` |
| Fallback chains | Implemented | Priority fallback chains per role with rate-limit and timeout failover |
| LiteLLM as single model access layer | Implemented | `litellm.completion(...)` in `HydraRouter.complete()` |
| Environment-variable credentials | Implemented | Dynamically resolves `CEREBRAS_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY` |
| Configurable provider endpoints | Implemented | Env overrides (`CEREBRAS_API_BASE`, `GROQ_API_BASE`, etc.) and role overrides (`HYDRAMEDA_CODER_MODEL`) |
| Structured output validation | Implemented | `OutputValidator` (Pydantic schema, XML `<file>` extraction, Markdown spec structure) |
| Token usage tracking | Implemented | High-precision prompt/completion/total token tracking in `RouterTelemetry` |
| Latency tracking | Implemented | Sub-millisecond timer per invocation in `ModelCallMetrics` |
| Model failure logging | Implemented | Structured logging on provider failures and fallback transitions |
| Gateway request auth | Implemented | Bearer token verified against `MASTER_KEY` (401 on missing/mismatch) |
| Port 4000 single-owner | Implemented | Gateway defaults to `127.0.0.1:4001` (`GATEWAY_PORT`/`GATEWAY_HOST`); LiteLLM on 4000 |
| All 6 roles in `litellm_config.yaml` | Implemented | `litellm/litellm_config.yaml` with aliases preserved |

---

## Memory / RAG

| Feature | Status | Evidence |
|---|---|---|
| FastEmbed `bge-small-en-v1.5` | Implemented | `preprocessor.get_embedder` |
| LanceDB table `obsidian_notes` | Implemented | `~/hydrameda/lancedb_data` |
| Auto-seed empty vault | Implemented | `Specs/hydrameda-architecture.md` |
| Hybrid (dense + sparse) search | Missing | Dense `tbl.search` only; MCP docstring overclaims |
| LanceDB overwrite on sync | Resolved | Uses `merge_insert` upsert instead of destroying table |
| AST ignores `.python-3.12` / hidden dirs | Implemented | `IGNORE_DIRS` + hidden part exclusion in `preprocessor.py` |
| Env-overridable vault | Implemented | `OBSIDIAN_VAULT_PATH` |
| Env-overridable hydrameda root | Implemented | `HYDRAMEDA_ROOT` supported across all modules |

---

## Git worktree isolation and patch application

Isolated patch application and safe repository modifications are provided by `code_engine/` and enforced via `PatchEngine`.

| Feature | Status | Evidence |
|---|---|---|
| `git worktree add -b hydrameda/{task_id}` | Implemented | `create_isolated_worktree` |
| Portable root worktrees | Implemented | `HYDRAMEDA_ROOT / "worktrees"` |
| Prune + force replace same task_id | Implemented | `worktree remove --force`, `branch -D` |
| Auto-init repo if needed | Implemented | empty commit |
| Isolation from host working tree | Implemented | separate worktree path |
| Human merge into a project | Implemented | MCP `merge_verified_worktree` enforces verified build commits and validates destination safety |
| Worktree TTL cleanup | Implemented | `scripts/prune_worktrees.py` (`--days N`, dry-run & live prune) |

---

## MCP and IDE

| Feature | Status | Evidence |
|---|---|---|
| 9 MCP tools (`Hydrameda-Brain`) | Implemented | `mcp_server/server.py` (6 read-only tools in `coding_agent`, the default; 9 only with explicit `HYDRAMEDA_MCP_PROFILE=full`) |
| stdio + SSE | Implemented | `--sse` vs default stdio |
| `mcp` package | Implemented | `MCPServer as FastMCP` fallback under `mcp==2.3.0` |
| Fatal error on missing MCP library | Implemented | Exits with install guidance instead of dummy silent stub |
| Worktree verification badge & filter | Implemented | `list_verified_worktrees(verified_only=...)` |
| Portable wrappers `hydrameda`, `hydrameda-merge`, `hydrameda-voice` | Implemented | `scripts/hydrameda`, `scripts/hydrameda-merge`, `scripts/hydrameda-voice` in repo |
| OpenCode MCP bridge & scoping | Implemented | `opencode.json` (`opencode v2.4.3`, `mcp.servers.hydrameda`, `HYDRAMEDA_ALLOWED_REPOS`); see [OPENCODE_INTEGRATION.md](OPENCODE_INTEGRATION.md) |
| LangGraph → OpenCode coding adapter | Implemented (v1, opt-in, `HYDRAMEDA_CODER_BACKEND=opencode`); **live smoke test pending** | `code_engine/opencode_adapter.py`, `code_engine/opencode_sandbox_launcher.py`, `graph.py` `_generate_with_opencode`; tests `tests/test_opencode_adapter.py`, `tests/test_opencode_graph.py` (fake OpenCode, fake local model) |

---

## Stage 5 Hermes / n8n

| Feature | Status | Evidence |
|---|---|---|
| HTTP bridge :5679 | Implemented | `hermes_bridge.py` |
| Edge-TTS outbox | Implemented | optional import; try/except |
| Concurrent jobs | Implemented | thread per request with status detection |
| Machine-readable pipeline status | Implemented | Return code checked; `sys.exit` in `graph.py` |
| n8n 2-node workflow JSON | Implemented | `n8n_hydrameda_workflow.json` |
| Autonomous `--auto-approve` bridge calls | Implemented | Injected in `hermes_bridge.py` and `backlog_runner.sh` |

---

## Benchmarks and ops scripts

| Feature | Status | Evidence |
|---|---|---|
| Multi-suite harness | Implemented | `evaluate_benchmark.py` |
| Recorded 30-task JSON | Implemented | matches README; dated 2026-11-04 |
| `humaneval_full.jsonl` / `securityeval_full.jsonl` | Implemented | present on disk (164 / 121 lines) |
| Empirical self-healing distinction | Implemented | Rigorous schema distinction (zero-shot initial pass vs iterative repair) & archiving |
| `requirements.txt` / `pytest.ini` | Implemented | `requirements.txt` pinned; root `pytest.ini` configured |
| `setup_stage1.sh` safe re-run | Resolved | Idempotent config preservation; backups created |
| `fix_*.py` (7 files) | Archived | Moved to `langgraph_engine/archive/` with documentation |
| Hydrameda unit tests | Implemented | 77/77 passed across 8 test suites |

---

## Repository-Wide Code Engine (`code_engine/`)

| Module | Status | Evidence / Notes |
|---|---|---|
| `change_manifest.py` | Implemented | `FileOperation`, `FileChange`, `ChangeManifest` models with SHA256 `manifest_hash` binding |
| `repository_mapper.py` | Implemented | Tree-sitter & AST mapper; extracts classes, functions, imports, dependencies |
| `file_selector.py` | Implemented | Lexical and symbol scoring for relevant file & dependency selection |
| `diff_generator.py` | Implemented | Standard unified diff generation (`difflib`) and additions/deletions statistics |
| `patch_validator.py` | Implemented | Path traversal check (`..`, absolute), boundary containment, delete authorization |
| `patch_engine.py` | Implemented | Pre-validation, atomic backup preservation, isolated application & rollback |
| `governance.py` | Implemented | Risk assessment (LOW/MED/HIGH/CRITICAL), review display formatting, cryptographic hash binding, stale approval revocation, and SafeConsolidator with rollback |

---

## Confirmed vs stale prior-audit rows

| Prior claim | Current status |
|---|---|
| Docker missing cap-drop / read-only | **Fixed in source.** Flags are in `graph.py` with `--pids-limit 100`, `--user 1000:1000`, `--network none`, `--cap-drop ALL`, `--read-only`, tmpfs. |
| Node 4 print-only, no LLM | **Fixed in source.** `call_llm("hybrid-coder")` is present. |
| `call_llm` docstring inverted | **Fixed in source.** Docstring matches direct-first order. |
| README 3 retries vs code 4 retries as contradiction | **Resolved.** Exactly 3 repair attempts capped in `repair_agent`. |
| Two-file generation | **Upgraded.** Replaced by repository-wide multi-file Code Engine with AST mapping. |
| LiteLLM bypass | Intentional direct-first design; LiteLLM used as fallback. |
| No human interrupt | **Resolved.** Native LangGraph `interrupt(...)` in `approval_gate`. |
| Auto git commit + MCP copy | Commits only on verified pass; MCP merge enforces verified commits. |
| `~/hydrameda` assumption | **Resolved.** `HYDRAMEDA_ROOT` environment variable supported across all modules. |

---

## 2026-12-26 audit remediation

See [AUDIT_REPORT_2026-12-26.md](AUDIT_REPORT_2026-12-26.md). Tests: `tests/test_security_boundaries.py`.

| Change | Status |
|---|---|
| Agent file names restricted to `[A-Za-z0-9_.-]`; harness-control files (`conftest.py`, `sitecustomize.py`, `pytest.ini`, `pyproject.toml`, `*.pth`, `.hydrameda_verification.json`, …) not agent-writable | Implemented |
| Verification targets validated and shell-quoted before reaching the sandbox | Implemented |
| MCP default profile `coding_agent`; fail closed on unknown profile or unsupported tool removal | Implemented |
| Hermes bridge requires `X-Hydrameda-Token` (`HYDRAMEDA_BRIDGE_TOKEN`), `application/json`, ≤64 KiB, `repo_path` in allowlist | Implemented |
| Worktree provisioning refuses an existing `hydrameda/<task>` branch (no more `git branch -D`) | Implemented |
| SafeConsolidator stages only manifest paths and the record, re-checks content bytes, refuses merge into a dirty main tree | Implemented |
| Test suite isolated from live worktrees, branches, vault, LanceDB and experience store | Implemented |
| LangGraph → OpenCode execution adapter | Missing |
| bwrap sandbox backend (Docker is the active sandbox) | Missing |
