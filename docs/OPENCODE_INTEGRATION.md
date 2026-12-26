# Hydrameda: OpenCode Integration & Scoped MCP Bridge

> Last updated: 2026-12-05  
> Verified against: `opencode v2.4.3` (re-checked 2026-12-26 on `opencode v2.5.1`: `opencode mcp list` → `hydrameda connected`), `mcp==2.3.0`, and live checkout `/home/daman/hydrameda` (`9b38487` + Phase 1 MCP changes)  
> Scope: OpenCode-to-Hydrameda MCP wiring (`opencode.json` + `mcp_server/server.py` tool scoping) and controlled E2E test results

---

## 1. Architecture Roles

* **Hydrameda (Central Orchestrator):** Remains the sole orchestrator via its 15-node LangGraph state machine (`langgraph_engine/graph.py`), SQLite checkpointer (`state.db`), Obsidian/LanceDB RAG (`langgraph_engine/preprocessor.py`), independent `VerificationPipeline` (`verification_engine/pipeline.py`), and `SafeConsolidator` human-approval gates (`code_engine/governance.py`).
* **OpenCode (Coding Executor):** Connects as a scoped coding agent client over `stdio` MCP using `opencode.json`. OpenCode reads project specs, Obsidian memory, AST skeletons, and worktree state from Hydrameda while keeping sensitive operations, merges, and unrestricted shell access locked behind explicit approval or hard denial.

```mermaid
flowchart LR
    OC["OpenCode v2.4.3\n(opencode.json permissions)"] -->|"stdio MCP\n(HYDRAMEDA_MCP_PROFILE=coding_agent)"| MCP["mcp_server/server.py\n(Hydrameda-Brain: 6 read-only tools)"]
    MCP -->|"ObsidianRAG + AST + State"| Core["Hydrameda Core\n(ObsidianVault, LanceDB, worktrees/, state.db)"]
    MCP -.->|"Disabled in coding_agent profile:\napprove_task, merge_verified_worktree,\ntrigger_autonomous_build"| Blocked["Blocked / Operator-Only"]
```

> **Current Implementation Boundary:** The MCP connection and tool/directory scoping (`opencode.json` + `mcp_server/server.py`) are **implemented and verified**. The LangGraph → OpenCode **execution adapter v1** (`code_engine/opencode_adapter.py`) is implemented and tested with a fake OpenCode process and a fake local model. It is **off by default**, and a live run against local Ollama has **not** been done yet. See §9.

---

## 2. How OpenCode Connects to Hydrameda's MCP Server

OpenCode `v2.4.3` loads project configuration from `/home/daman/hydrameda/opencode.json` using the `mcp.servers.<name>` schema:

* **Transport:** Local `stdio` (`"type": "local"`), spawned on demand by OpenCode.
* **Server Entry Point:** `/home/daman/hydrameda/.venv/bin/python /home/daman/hydrameda/mcp_server/server.py` (`Hydrameda-Brain`).
* **Profile & Scope Environment Variables:**
  * `HYDRAMEDA_ROOT=/home/daman/hydrameda`
  * `OBSIDIAN_VAULT_PATH=/home/daman/ObsidianVault`
  * `HYDRAMEDA_MCP_PROFILE=coding_agent`
  * `HYDRAMEDA_ALLOWED_REPOS=/home/daman/hydrameda`

Under `mcp==2.3.0`, `mcp_server/server.py` resolves `from mcp.server.mcpserver import MCPServer as FastMCP` and calls `apply_mcp_tool_policy()` after tool registration.

---

## 3. Configuration & Setup Instructions

### Project Configuration (`opencode.json`)
The repository includes `/home/daman/hydrameda/opencode.json`:

```json
{
  "mcp": {
    "servers": {
      "hydrameda": {
        "type": "local",
        "command": [
          "/home/daman/hydrameda/.venv/bin/python",
          "/home/daman/hydrameda/mcp_server/server.py"
        ],
        "environment": {
          "HYDRAMEDA_ROOT": "/home/daman/hydrameda",
          "OBSIDIAN_VAULT_PATH": "/home/daman/ObsidianVault",
          "HYDRAMEDA_MCP_PROFILE": "coding_agent",
          "HYDRAMEDA_ALLOWED_REPOS": "/home/daman/hydrameda"
        }
      }
    }
  }
}
```

### Operator / Setup Steps
1. Verify OpenCode detects the server from `/home/daman/hydrameda`:
   ```bash
   cd /home/daman/hydrameda
   opencode debug config
   opencode mcp list
   ```
2. Connect an authenticated LLM provider in OpenCode (`opencode auth login`) before running `opencode run` coding tasks (see **Known Limitations** regarding free-tier quota and local 3B models).
3. Build the Docker verifier image if running `VerificationPipeline` checks:
   ```bash
   docker build -t hydrameda-verifier:latest -f Dockerfile.verifier .
   ```
4. Preserve `/home/daman/.config/opencode/service.json` and `/home/daman/.hermes/*`; project-level `opencode.json` does not alter global OpenCode or Hermes settings.

---

## 4. Required Dependencies & Versions

Verified in `/home/daman/hydrameda/.venv` and host binaries:

| Component | Verified Version / Path | Role |
|---|---|---|
| Python | `3.12.16` (`/home/daman/hydrameda/.venv/bin/python`) | Hydrameda runtime |
| OpenCode CLI | `opencode v2.4.3` (`/usr/bin/opencode`) | Coding agent CLI & MCP client |
| `mcp` | `2.3.0` (`mcp.server.mcpserver.MCPServer`) | FastMCP-compatible MCP server |
| `langgraph` / `langgraph-checkpoint-sqlite` | `1.2.18` / `3.1.2` | Orchestration & SQLite checkpoints |
| `lancedb` / `fastembed` | `0.41.0` / `0.9.1` | Obsidian vector retrieval |
| `tree-sitter` / `tree-sitter-language-pack` | `0.26.0` / `1.22.1` | AST repository map extraction |
| `ruff` / `mypy` / `bandit` / `pytest` | `0.17.3` / `2.4.1` / `1.9.4` / `9.2.0` | Static checks & verification |

---

## 5. Security Restrictions & Approval Boundaries

### MCP Tool Scoping (`mcp_server/server.py`)
`apply_mcp_tool_policy()` enforces least privilege. **Since 2026-12-26 it fails closed:**

* `coding_agent` is the **default** when `HYDRAMEDA_MCP_PROFILE` is unset. `full` (exposes `approve_task`, `merge_verified_worktree`, `trigger_autonomous_build`) must be set explicitly, and only for operator-driven clients. An MCP client is an LLM, so `approve_task` in `full` lets the agent approve its own work.
* An unknown profile value, or an MCP library that cannot remove tools, makes the server refuse to start.
* `HYDRAMEDA_ALLOWED_REPOS` unset means `HYDRAMEDA_ROOT` only (it used to mean "any path"). `merge_verified_worktree` targets must also be inside it.
* "Verified" now means only a **committed, unmodified** `.hydrameda_verification.json` written by `SafeConsolidator` whose `task_id` matches the worktree. The old fallback on the commit-message text `verified autonomous build` is gone.


| Tool | `full` (Operator) | `coding_agent` (OpenCode) | Restriction |
|---|---|---|---|
| `get_active_specs` | Enabled | Enabled | Reads `<OBSIDIAN_VAULT_PATH>/Specs/*.md` |
| `query_obsidian_memory` | Enabled | Enabled | Dense search over `obsidian_notes` |
| `get_repo_ast_map` | Enabled | Enabled | Confined to `HYDRAMEDA_ALLOWED_REPOS` (`Path.is_relative_to`) |
| `list_verified_worktrees` | Enabled | Enabled | Read-only worktree inspection |
| `inspect_worktree_diff` | Enabled | Enabled | Confined to `worktrees/` via `validate_task_id` |
| `get_task_status` | Enabled | Enabled | Read-only checkpoint & interrupt status |
| `trigger_autonomous_build` | Enabled | **Removed** | Prevents unapproved background runs |
| `approve_task` | Enabled | **Removed** | Prevents agent self-approval |
| `merge_verified_worktree` | Enabled | **Removed** | Prevents unapproved file writes / `force=True` |

Additional tool names can also be suppressed via `HYDRAMEDA_MCP_DISABLED_TOOLS` (comma-separated).

### OpenCode Permission Rules (`opencode.json`)
* **Secret Protection (`read` / `edit`):** `*.env`, `*.env.*`, `**/.env*`, `**/.git/credentials`, `**/.ssh/**`, and `.git/**` edits are `deny` (`*.env.example` allowed for read).
* **Directory Confinement:** `external_directory` is `deny`.
* **Shell Guardrails (`bash`):**
  * Allowed read-only checks: `git status*`, `git diff*`, `git log*`, `ruff check *`, `mypy *`
  * Explicitly denied destructive commands: `git push*`, `git reset*`, `git clean*`, `rm *`
  * Approval-gated (`ask`): `*` (default), `pytest *`, `git commit*`, `git checkout*`, all file `edit` operations, and `doom_loop`.

---

## 6. How to Run Integration Tests & Observed Results

> **Warning:** Do **not** run `pytest` directly inside `/home/daman/hydrameda` if you have active `task-*` or `test-*` worktrees: `tests/conftest.py` defines an `autouse` `clean_test_worktrees` fixture that deletes `worktrees/test-*` and `worktrees/task-*`.

### Verification Commands (Safe on Live Repo)
```bash
# 1. Lint & type-check the MCP server
/home/daman/hydrameda/.venv/bin/ruff check /home/daman/hydrameda/mcp_server/server.py
/home/daman/hydrameda/.venv/bin/mypy /home/daman/hydrameda/mcp_server/server.py

# 2. Validate OpenCode configuration & MCP server connection
cd /home/daman/hydrameda
opencode debug config
opencode mcp list

# 3. Direct stdio MCP profile & directory-confinement probe
/home/daman/hydrameda/.venv/bin/python -c "
import asyncio, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(
        command='/home/daman/hydrameda/.venv/bin/python',
        args=['/home/daman/hydrameda/mcp_server/server.py'],
        env={
            **os.environ,
            'HYDRAMEDA_ROOT': '/home/daman/hydrameda',
            'OBSIDIAN_VAULT_PATH': '/home/daman/ObsidianVault',
            'HYDRAMEDA_MCP_PROFILE': 'coding_agent',
            'HYDRAMEDA_ALLOWED_REPOS': '/home/daman/hydrameda',
        },
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print([t.name for t in (await s.list_tools()).tools])
            print((await s.call_tool('get_repo_ast_map', {'repo_path': '/etc'})).content[0].text)

asyncio.run(main())
"
```

### Actual Integration Test Results (2026-12-05, `/tmp/hydrameda_opencode_e2e_001`)

| Check | Result | Observed Evidence |
|---|---|---|
| `ruff check` & `mypy` on `mcp_server/server.py` | **PASSED** | `All checks passed!`; `Success: no issues found in 1 source file` |
| `opencode debug config` & `opencode mcp list` | **PASSED** | Loaded `opencode.json` (25 normalized permissions); `✓ hydrameda  connected` (`mcp connected server=hydrameda tools=6` in `opencode.log`) |
| `stdio` MCP tool scoping (`coding_agent` vs `full`) | **PASSED** | `coding_agent` returned 6 tools; `full` returned 9 tools; `get_repo_ast_map('/etc')` returned `❌ Security Error: Repository path '/etc' is outside HYDRAMEDA_ALLOWED_REPOS.` |
| OpenCode task via `opencode/deepseek-v4.1-flash-free` | **FAILED** | HTTP `429 FreeUsageLimitError`: `Free usage limit reached` |
| OpenCode TDD task via `ollama/qwen2.5-coder-3b-64k:latest` | **FAILED** | Exited `0` in `2m28s` with fabricated JSON claiming `test_slugify.py`/`slugify.py` passed, but emitted **0 tool calls** and wrote **0 files** on disk |
| Hydrameda `VerificationPipeline.run_all_checks()` | **FAILED (Fail-Closed)** | Correctly rejected the empty/unverified workspace (`overall_status: "failed"`); static checks reported `"No python files found in worktree."`; Docker checks (`ruff`, `mypy`, `bandit`, `pytest`) exited `125` because `hydrameda-verifier:latest` image was missing locally |

---

## 7. Known Limitations

1. **No LangGraph → OpenCode Adapter Yet:** `langgraph_engine/graph.py` still calls internal LLM roles (`node_code_builder` / `node_repair_agent`); automated task handoff from LangGraph to `opencode run` is not yet implemented.
2. **Model Availability & Tool-Calling Reliability:** OpenCode's unauthenticated free tier (`opencode/*-free`) is quota-limited (`429`), while local `ollama/qwen2.5-coder-3b-64k:latest` is too small/slow on CPU (`~2.5m` per turn) and hallucinated completion JSON instead of executing tool calls.
3. **Missing `hydrameda-verifier:latest` Image & Error Classification:** `VerificationPipeline` fails with Docker exit `125` until `hydrameda-verifier:latest` is built from `Dockerfile.verifier`, and currently categorizes Docker exit `125` on `ruff` as `SYNTAX_ERROR` in `failure_diagnostics`.
4. **OpenCode Service Boot Race & `--standalone` Behavior:** Immediately after creating `opencode.json` in a new directory, OpenCode's background service takes ~1.4s to boot the location and connect MCP (`opencode mcp list` run before boot finishes prints `No MCP servers configured`). Additionally, `opencode mcp list --standalone` does not list project `opencode.json` servers.

---

## 8. Troubleshooting

| Symptom | Cause | Resolution |
|---|---|---|
| `opencode mcp list` prints `No MCP servers configured` right after creating `opencode.json` | Background service is still booting the new directory (`~1.4s`) or `--standalone` flag was passed | Wait 2 seconds and re-run `opencode mcp list` without `--standalone`; confirm with `opencode debug config` and `~/.local/share/opencode/log/opencode.log` |
| `FreeUsageLimitError` (`429`) during `opencode run` | Unauthenticated OpenCode free-tier quota exhausted | Run `opencode auth login` to connect a provider or configure a capable OpenAI-compatible provider in `opencode.json` |
| Local Ollama model (`qwen2.5-coder-3b-64k`) outputs text instead of calling tools | 3B quantized CPU model fails multi-tool JSON orchestration | Use an authenticated tool-capable model; verify tool execution via `git status` and `VerificationPipeline` rather than model text |
| `get_repo_ast_map` returns `Security Error: ... outside HYDRAMEDA_ALLOWED_REPOS` | Requested `repo_path` is not under `HYDRAMEDA_ALLOWED_REPOS` | Add the approved directory to `HYDRAMEDA_ALLOWED_REPOS` (colon-separated) in `opencode.json` `environment` |
| `VerificationPipeline` fails `ruff`/`mypy`/`bandit`/`pytest` with exit `125` | `hydrameda-verifier:latest` Docker image not built locally | Run `docker build -t hydrameda-verifier:latest -f Dockerfile.verifier .` from `/home/daman/hydrameda` |

---

## 9. Execution adapter v1 (LangGraph → OpenCode)

The adapter's design and decisions are in [OPENCODE_ADAPTER_PLAN.md](OPENCODE_ADAPTER_PLAN.md).

**Enable** it (opt-in; the default backend is `llm`):

```bash
export HYDRAMEDA_CODER_BACKEND=opencode
export HYDRAMEDA_OPENCODE_MODEL=qwen2.5-coder-3b-32k
```

Optional variables:
* `HYDRAMEDA_OPENCODE_UPSTREAM` (default `127.0.0.1:11434`; must be loopback)
* `HYDRAMEDA_OPENCODE_TIMEOUT` (seconds, default 600)
* `HYDRAMEDA_OPENCODE_BIN`

**What happens in `node_code_builder`:**
1. **Context check.** The model's `num_ctx` must be ≤ min(32768, trained context), read from Ollama `/api/show` (metadata only). Otherwise the result is `MODEL_UNAVAILABLE`.
2. **Staging.** The task worktree's tracked and untracked files (regular files only, no `.git`) are copied to a fresh 0700 temp dir.
3. **Preflight probe** in the same bwrap profile. It must find:
   * only `lo`;
   * no route to host `127.0.0.1:11434`/`:4000` or the internet;
   * no host home, repo or worktree visible;
   * a read-only config;
   * the model reachable through the forwarder;
   * no credential-like environment variables;
   * `opencode debug config` resolving to exactly the mounted config, the requested model, no MCP, and shell/webfetch/external_directory denied.

   Any failure gives `SANDBOX_UNAVAILABLE` (or `MODEL_UNAVAILABLE` / `PROCESS_ERROR`), and OpenCode does not run.
4. **Run:**
   ```bash
   bwrap --unshare-all --die-with-parent --clearenv ... opencode run --standalone --archived --format json --model hydrameda-local/<tag> -- <prompt>
   ```
   * The config is `/run/hydrameda/opencode.json` (read-only), with `OPENCODE_DISABLE_PROJECT_CONFIG=1`.
   * The only egress is `/run/hydrameda/sock/model.sock`, served by the host-side `ModelForwarder`. It allows only `POST /v1/chat/completions` and `GET /v1/models` to the fixed loopback upstream, and strips the sandbox's auth headers.
   * Timeout and cancel kill the process group; `--die-with-parent` takes the sandbox down with it.
5. **Diff.** Hydrameda compares staging with its snapshot.
   * Any deletion, symlink, non-regular file, oversized or non-UTF-8 file, or path refused by `PatchValidator` (including harness-control and import-shadowing checks) gives `REJECTED_CHANGES`, and nothing is applied.
   * No changes gives `NO_CHANGES`.
6. **The normal path.** `PatchEngine` applies the changes to the task worktree, then `sandbox_verifier` runs (Docker), then the human consolidation interrupt, then `SafeConsolidator`.
   * Any non-`OK` adapter status sets `error`, and the new `route_after_code_builder` edge sends the task to `consolidator` (`NOT_REACHED`) without verifying.
   * OpenCode's own output is kept only as `opencode_result.agent_claims` (telemetry).

**Live smoke test (2026-12-26):** the path works end to end with the real binary and local Ollama, but `qwen2.5-coder-3b-32k` emitted tool calls as plain text, so the result was `NO_CHANGES`. See OPENCODE_ADAPTER_PLAN.md §9.

**Not yet done:**
* a live run with a local model that makes structured tool calls reliably;
* repair-agent wiring (`node_repair_agent` still uses the LLM path);
* whether the real `opencode` binary needs more read-only paths than `/usr` and `/etc/{passwd,group,nsswitch.conf,localtime}` inside the sandbox. The preflight `debug config` step will show this on the first live run.

