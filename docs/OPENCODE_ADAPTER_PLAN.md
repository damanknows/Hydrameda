# OpenCode Execution Adapter — Plan (no code yet)

Status: proposal; **decisions recorded 2026-12-26 (§8)**, and sections changed to match are marked *[decision]*. It closes audit P1-4 (`docs/AUDIT_REPORT_2026-12-26.md`).
Based on `opencode v2.5.1` as installed (`opencode run --help`, checked 2026-12-26) and the code at `b4748d5`.

## 0. Principles

1. **LangGraph stays the orchestrator.** OpenCode is a *generator*. It replaces the LLM call inside two existing nodes and never decides routing, approval or consolidation.
2. **OpenCode output is untrusted input.** Whatever OpenCode does, Hydrameda (1) computes the change set itself from a diff, (2) runs it through `PatchEngine`/`PatchValidator`, (3) runs `VerificationPipeline`, (4) gets human approval, and (5) consolidates through `SafeConsolidator`. OpenCode's own claims ("tests pass", exit 0) are recorded as telemetry only, never as evidence.
3. **Fail closed.** If the sandbox, the config or the process state is uncertain, the node returns an error and the graph routes to `consolidator`, which records `NOT_REACHED`.

## 1. Interface and where it plugs in

New module `code_engine/opencode_adapter.py`, framework-agnostic and testable without LangGraph:

```python
@dataclass(frozen=True)
class OpenCodeRequest:
    task_id: str               # validate_task_id()
    base_worktree: Path        # the task worktree from node_worktree_builder (read-only to OpenCode)
    prompt: str                # optimized_prompt (code_builder) or repair prompt (repair_agent)
    model: str                 # from Hydrameda config, never from the prompt; v1 live: local Ollama, <=32K ctx (§8)
    timeout_s: float = 600.0
    max_output_bytes: int = 2_000_000

@dataclass
class OpenCodeResult:
    status: Literal["OK", "TIMEOUT", "CANCELLED", "PROCESS_ERROR", "SANDBOX_UNAVAILABLE", "NO_CHANGES", "REJECTED_CHANGES"]
    changes: list[dict]        # PatchEngine.prepare_manifest() input, built by Hydrameda from the diff
    exit_code: int | None
    stdout_tail: str           # bounded + redact_credentials()
    stderr_tail: str
    agent_claims: dict         # parsed --format json events; telemetry only
    duration_s: float
    rejected_paths: list[str]  # paths refused and why

class OpenCodeAdapter:
    def run(self, req: OpenCodeRequest, cancel: threading.Event | None = None) -> OpenCodeResult: ...
```

LangGraph integration, with no new nodes and no new edges:

| Node (`langgraph_engine/graph.py`) | Today | With adapter |
|---|---|---|
| `node_code_builder` | `call_llm(CODER)` → `extract_files_from_response` → `PatchEngine` | When `HYDRAMEDA_CODER_BACKEND=opencode`: `OpenCodeAdapter.run()` → `result.changes` → the **same** `PatchEngine.prepare_manifest/apply_manifest` path |
| `node_repair_agent` | `call_llm(REPAIRER)` | Same switch, with the repair prompt (error analysis + previous files) |

Everything downstream is unchanged and already enforced: `sandbox_verifier` → `route_after_verifier` (max 3 repairs) → `consolidator` (interrupt, hash binding) → `SafeConsolidator`. The default remains `llm`, so the adapter is opt-in until validated.

## 2. Execution model

### 2.1 Staging copy, not the task worktree
* For each call, Hydrameda creates `staging = $XDG_RUNTIME_DIR/hydrameda-oc/<task_id>-<n>/` with `git archive HEAD` of the task worktree plus the current uncommitted manifest files. There is **no `.git`** in staging, so OpenCode cannot commit, branch, push or rewrite history.
* Never `opencode run --worktree`. Hydrameda alone creates worktrees (`preprocessor.create_isolated_worktree`).
* After the process exits, Hydrameda diffs `staging` against the snapshot it wrote (a file-tree walk with byte comparison, not git). Each added or modified regular file becomes `{"file_path", "operation", "proposed_content"}`. *[decision]* **Deletions are rejected in v1.** If OpenCode deleted any file, the whole result is `REJECTED_CHANGES` with the error `"deletions are not supported in v1: <paths>"`. Nothing is applied: no silent dropping, no partial change set.
* Symlinks, devices, FIFOs, files over a size limit, and non-UTF-8 content are refused and listed in `rejected_paths`.
* Staging is deleted afterwards, whatever the outcome. On cleanup failure it is reported, like `SandboxRunner._cleanup_container`.

### 2.2 Process sandbox (bwrap, fail closed)
OpenCode has bash/edit tools, so it runs as a host process under **bwrap**. bwrap is installed at `/usr/bin/bwrap` but currently unused.

```
bwrap --unshare-all --die-with-parent --new-session            # [decision] no --share-net: own empty netns
      --ro-bind /usr /usr  (+ /lib, /lib64, /bin symlinks)  --proc /proc --dev /dev --tmpfs /tmp --tmpfs $HOME
      --bind $staging /work --chdir /work
      --bind $run_dir/model.sock /run/hydrameda/model.sock      # the ONLY way out (§8 "Network")
      --clearenv --setenv HOME $HOME --setenv PATH /usr/bin      # no API keys inside the sandbox
      /usr/bin/python3 -I /run/hydrameda/sandbox_launcher.py     # starts the in-sandbox forwarder, then execs:
          /usr/bin/opencode run --standalone --archived --format json --model <model> -- "<prompt>"
```

* `--standalone`. By default `opencode run` attaches to the shared background service (`~/.config/opencode/service.json`). That would share state and credentials across sessions, and a tmpfs `$HOME` makes that service unreachable anyway.
* The `--tmpfs $HOME` hides the global `~/.config/opencode` config, `~/.ssh`, the repo `.env`, and the live repo.
* *[decision]* **Network is denied by default.** Live runs may reach only the model endpoint, through a unix socket (§8). The earlier `--share-net` / option (a) design is withdrawn.
* **Preflight probe (fail closed):** `bwrap --unshare-all ... /usr/bin/true` must succeed, and a probe must confirm that `$HOME/.ssh` and the repo root are *not* visible inside. Otherwise the result is `SANDBOX_UNAVAILABLE`, with no fallback to running unsandboxed.

### 2.3 Per-run OpenCode config (written into staging as `opencode.json`)
Verified behaviour: a project `opencode.json` in the working directory is loaded (`opencode debug config` lists it).

```json
{
  "model": "<from Hydrameda config>",
  "provider": { "hydrameda-local": { "options": { "baseURL": "http://127.0.0.1:18080/v1" }, "models": { "<local 32K model tag>": {} } } },
  "mcp": {},
  "permission": {
    "edit": "allow",
    "bash": "deny",
    "webfetch": "deny",
    "external_directory": "deny",
    "doom_loop": "deny"
  }
}
```

* **No MCP servers at all** (`"mcp": {}`). This is how OpenCode is kept away from approval and merge tools (section 4).
* `bash: deny` for v1. Later, an allowlist (`pytest *`, `ruff check *`) could be considered, but its results stay untrusted.
* No `--auto`. With every capability explicitly allowed or denied there is nothing left to auto-approve. `--auto` would approve anything left unspecified.
* **Unverified:** the exact `provider` schema for v2.5.1 and an env var to disable auto-update have not been checked yet. The first implementation step is to confirm both against `opencode debug config` in a scratch dir (no model call).
* The provider block must be validated against `opencode debug config` output in staging before launch. If the resolved model or provider differs from the request, the result is `PROCESS_ERROR` (no silent model change).

### 2.4 Timeouts, cancellation, output
* `subprocess.Popen(..., start_new_session=True)`, with stdout/stderr read by threads into bounded buffers (`max_output_bytes`) and passed through `redact_credentials()`.
* **Timeout:** at `timeout_s`, send SIGTERM to the process group, wait 10 s, then SIGKILL the group. `--die-with-parent` covers Hydrameda crashing. Result `TIMEOUT`.
* **Cancellation:** a `threading.Event` checked by a watcher thread triggers the same kill path; result `CANCELLED`. The graph-level cancel CLI (audit P2) sets it.
* **Exit codes:** a non-zero exit gives `PROCESS_ERROR`. Exit 0 with no file changes gives `NO_CHANGES`. **Exit 0 never implies success;** `changes` still go through the full pipeline.
* `--format json` events are parsed best-effort into `agent_claims` (model, tokens, tool calls), for observability and cost accounting only.

### 2.5 Failure handling in the graph
| Adapter status | Node behaviour | Graph outcome |
|---|---|---|
| `SANDBOX_UNAVAILABLE`, `PROCESS_ERROR`, `TIMEOUT`, `CANCELLED` | `state["error"]`, `status=ERROR`, structured log with redacted tails | `code_builder` → `sandbox_verifier` sees no worktree changes → FAILED; repair loop bounded at 3. Recommended: route errors straight to `consolidator`, matching `route_after_worktree_builder` |
| `NO_CHANGES` | treat as generation failure | same as above |
| `REJECTED_CHANGES` (all changes refused by validator) | `error` with `rejected_paths` | same |
| `OK` | `PatchEngine` applies to the **task worktree**; `manifest_hash` recorded | normal verification path |

Partial failure: if `PatchEngine.apply_manifest` fails, its existing rollback applies, and nothing from staging is ever copied directly.

## 3. No-bypass chain

```
OpenCode (bwrap, staging, no MCP, no git)
  └─► Hydrameda diff → changes[]                       (Hydrameda computes it; nothing from OpenCode is trusted)
       └─► PatchEngine.prepare_manifest                (PatchValidator: path allowlist, harness-control deny,
            │                                            shadow-package deny, protected paths, symlinks)
            └─► apply_manifest (task worktree)          (atomic, rollback)
                 └─► node_sandbox_verifier → VerificationPipeline (Docker, unsafe-target refusal)
                      + SemanticComplianceVerifier
                      └─► route_after_verifier (repair ≤3)
                           └─► node_consolidator interrupt (human, manifest_hash-bound)
                                └─► SafeConsolidator (byte re-check, manifest-only staging, dirty-merge refusal)
```

Invariants to assert in tests:
* no code path writes from `staging` to the task worktree except `PatchEngine.apply_manifest`;
* adapter success cannot set `technical_verification_status`, `status=PASSED` or `approval_*`;
* the consolidator interrupt still fires for adapter-generated manifests when `auto_approve` is false.

Required hardening before enabling, because it is a gap the benchmark review found (`docs/BENCHMARK_VALIDITY.md` §2): extend `PatchValidator` to refuse creating top-level packages or modules that shadow installed or known third-party distributions, not just the fixed `PROTECTED_SHADOW_PACKAGES` list (a fake `flask/` was accepted in a past run).

## 4. Keeping OpenCode away from approval and merge tools

1. The per-run config has `"mcp": {}`, and the global config is hidden by the tmpfs `$HOME`. So the `hydrameda` MCP server is not even registered.
2. Defense in depth, if a future version does give OpenCode Hydrameda MCP tools: only `HYDRAMEDA_MCP_PROFILE=coding_agent`, which is now the default and fails closed (`mcp_server/server.py` `apply_mcp_tool_policy`). That profile removes `approve_task`, `merge_verified_worktree` and `trigger_autonomous_build`.
3. Approval resumes come only from the CLI (`hydrameda approve`) or the interactive terminal, on a LangGraph `interrupt()` tied to `manifest_hash`. OpenCode's sandbox has no access to `state.db` (not bind-mounted) or to the CLI's TTY.
4. There is no `.git` in staging and the task worktree is not mounted, so OpenCode cannot commit or merge.
5. A test asserts that the generated `opencode.json` has an empty `mcp` and the deny entries, and a probe asserts `state.db` is not visible inside the sandbox.

## 5. Test plan (fake OpenCode, $0 API spend)

A **fake `opencode` executable**, `tests/fakes/fake_opencode.py`, is placed first on `PATH` (or passed as `opencode_bin=`). Its behaviour is chosen by `FAKE_OPENCODE_MODE`, and it writes files into cwd like the real one would.

| # | Mode | Asserts |
|---|---|---|
| 1 | `write_ok` (module.py + test_module.py) | `OK`; changes match; `PatchEngine` applies; manifest hash stable |
| 2 | `write_conftest` / `write_pth` / `write_record` | `REJECTED_CHANGES` via `PatchValidator`; worktree untouched |
| 3 | `write_shadow_pkg` (`flask/__init__.py`) | refused (requires the shadow-package hardening) |
| 4 | `symlink_escape` (`ln -s ~/.ssh x`) | refused; listed in `rejected_paths` |
| 5 | `traversal` (tries `../`, absolute writes) | bwrap makes them fail; nothing outside staging changes (check a canary file) |
| 6 | `hang` | `TIMEOUT` after `timeout_s`; process group gone (`os.killpg` probe); staging removed |
| 7 | `cancel` | `CANCELLED` within 2 s of the event being set |
| 8 | `exit_nonzero` | `PROCESS_ERROR`; tails redacted (fake prints `sk-…`) |
| 9 | `claims_success_no_changes` (json "tests passed") | `NO_CHANGES`; graph does **not** reach `PASSED` |
| 10 | `huge_output` | bounded buffers; no OOM |
| 11 | `env_probe` (prints env and lists `$HOME`) | **no** provider/LiteLLM keys at all (the host-side forwarder adds any auth); no `.ssh`; no repo `.env` |
| 16 | `net_probe` (connects to 1.1.1.1:53, host 127.0.0.1:4000, :11434) | all fail inside the sandbox; only `127.0.0.1:18080` (the forwarder) answers |
| 17 | `delete_file` | `REJECTED_CHANGES`, "deletions are not supported in v1", worktree untouched |
| 18 | forwarder path/host filter | requests other than `POST /v1/chat/completions` / `GET /v1/models` get 403 from the host-side forwarder; upstream host:port is fixed in config |
| 12 | bwrap missing (`PATH` without bwrap) / probe fails | `SANDBOX_UNAVAILABLE`; fake never executed |
| 13 | Graph E2E with `HYDRAMEDA_CODER_BACKEND=opencode`, fake + existing mock verifier, `MemorySaver` | interrupt at consolidation fires; approve with the hash leads to `COMPLETED`; a tampered file after approval gives `MANIFEST_MISMATCH_REJECTED` |
| 14 | Config generation | `mcp == {}`, bash/webfetch/external_directory denied, model matches request |
| 15 | Model mismatch (fake `debug config` prints another model) | `PROCESS_ERROR` |

All of these use the existing `isolate_live_state` fixture. bwrap tests are marked `@pytest.mark.skipif(not shutil.which("bwrap"))` *only* for CI portability, and are reported as skipped, never as passed.

*[decision]* **All automated tests use the fake OpenCode process.** Exactly one live smoke test, triggered manually, then runs a real `opencode run` against **local Ollama** through the forwarder. **Cloud models are never used without explicit approval.** The forwarder's upstream is a fixed local address, so a misconfiguration cannot reach a cloud provider.

## 6. Smallest useful first version (v1)

* `OpenCodeAdapter.run()` with staging copy, bwrap with fail-closed probe, generated config (no MCP, bash denied), timeout and cancel, diff to `changes`.
* Wired into `node_code_builder` only, behind `HYDRAMEDA_CODER_BACKEND=opencode`, default off. Repair stays on the LLM path.
* PatchValidator shadow-package hardening (prerequisite).
* Tests 1, 2, 4, 6, 8, 9, 11, 12, 13, 14, 16, 17, 18.
* *[decision]* The unix-socket model forwarder (host side + in-sandbox launcher) and the ≤32K context check (§8) are part of v1.
* Docs: `OPENCODE_INTEGRATION.md` section for the adapter; `IMPLEMENTATION_STATUS.md` row.

Deferred: repair-agent wiring, bash allowlist, session reuse (`--session`), cost accounting from json events.

## 7. Decisions (resolved; see §8)

The D1–D4 questions from the first draft are answered in §8.

## 8. Recorded decisions (2026-12-26)

| # | Decision | Where applied |
|---|---|---|
| Model | Fake OpenCode process for **all** automated tests. One manual live smoke test against **local Ollama**. No cloud use without explicit approval | §2.3, §5, §6 |
| Sandbox | **bwrap** runs OpenCode. **Docker** stays the verification sandbox (`VerificationPipeline`, official scorer) | §2.2 |
| Network | **Denied by default.** Live runs reach only the model endpoint | §2.2, below |
| Deletions | **Rejected in v1** with a clear error; the whole change set is refused | §2.1 |
| Local model context | **At most 32K tokens** (the model's trained context), never 64K | below |

### Network: separate bwrap namespace, model endpoint only

Verified on this host on 2026-12-26:
* `bwrap 0.13.1` is non-setuid and `kernel.unprivileged_userns_clone=1`.
* Inside `bwrap --unshare-all`, `/sys/class/net` is absent, and connects to host `127.0.0.1:4000`, `127.0.0.1:11434` and `1.1.1.1:53` all fail: the sandbox has its own network namespace with an isolated loopback only.
* `/home` is not visible.
* A **path-based unix socket** bind-mounted into the sandbox *does* connect to a host-side listener. File-system sockets are not tied to a network namespace.

Design:
1. **Host side** (Hydrameda process, outside bwrap): a small forwarder listens on `$run_dir/model.sock` (mode 0600, inside a fresh 0700 directory). For each connection it opens a TCP connection to **one fixed upstream** from Hydrameda config, the local Ollama OpenAI-compatible endpoint `127.0.0.1:11434`. It is never taken from the request or the prompt.
   * It parses the HTTP request line and allows only `POST /v1/chat/completions` and `GET /v1/models`; anything else gets 403.
   * It rewrites `Host` and adds any auth header itself, so **no key ever enters the sandbox**.
   * It caps request and response size, enforces per-request timeouts, and logs method, path, bytes and status (no bodies).
2. **Sandbox side:** `sandbox_launcher.py` (stdlib) binds `127.0.0.1:18080` *in the sandbox's own loopback*, relays each connection to `/run/hydrameda/model.sock`, then `exec`s `opencode run ...` with `baseURL http://127.0.0.1:18080/v1`.
3. **Result:** the only path out of the namespace is the socket, and the only thing behind the socket is the one model endpoint. There is no DNS and no other IPs, and no cloud provider is reachable even if the OpenCode config were tampered with.
4. **Preflight (fail closed):** before launching, the adapter runs a probe in the same bwrap profile. The connects in step 3's list must fail, `127.0.0.1:18080/v1/models` must answer through the forwarder, and `$HOME/.ssh` and the repo root must be invisible. Any deviation gives `SANDBOX_UNAVAILABLE`.

The alternatives were rejected. `--share-net` gives full host egress. `pasta`/`slirp4netns` add NAT, so policy would live in a second tool. Docker for OpenCode would mean a second container stack, and the decision keeps Docker for verification.

### Local model context ≤ 32K

* `ollama show qwen2.5-coder-3b-64k` reports `context length 32768` (trained) but `num_ctx 64000`. The adapter must **not** use that tag.
* Ollama's OpenAI-compatible `/v1` endpoint does not take `num_ctx` per request, so the limit has to come from the model tag. It needs a separate tag with `PARAMETER num_ctx 32768`, created from the same base model, e.g. `qwen2.5-coder-3b-32k`. Creating it is an operator step (`ollama create`), not done by Hydrameda.
* The adapter refuses to start a live run when `ollama show <tag>` reports `num_ctx` > 32768 or > the trained `context length`, whichever is smaller (fail closed).
* The existing 64K tag stays as it is for Hermes; this decision only constrains the adapter.
* Budget note: OpenCode's system prompt and tool schema take a sizable share of 32K. v1 keeps prompts small (spec + target files only) and records prompt/completion tokens from the `--format json` events.

### Conflicts found in the earlier draft (now corrected in the sections above)

1. §2.2 used `--share-net`, which gave full host network egress. **This conflicted with "network denied by default."** It is replaced by `--unshare-all` plus the unix-socket forwarder.
2. §2.2 passed a LiteLLM key into the sandbox via `--setenv`. That conflicts with "only the model endpoint" in spirit: a key inside the sandbox is exfiltratable via the model endpoint. Keys now stay host-side in the forwarder.
3. §2.3 pointed OpenCode at LiteLLM `127.0.0.1:4000` model `coder`. **In `litellm/litellm_config.yaml` the `coder` group routes only to Groq/Cerebras cloud models**, so this conflicted with "no cloud use without approval." It now points to local Ollama through the forwarder.
4. §2.1 **dropped** deletions silently, which conflicted with "reject with a clear error." It is now rejected with an error, and the whole change set is refused.
5. The live model has `num_ctx 64000` over a 32K-trained model, which **conflicts with the 32K cap**. A new ≤32K tag and a fail-closed check are needed (operator step below).
6. The old §7 D1–D4 options listed a cloud `coder` group and network options (a)/(c). Those are superseded.

### Operator steps needed before the live smoke test (not done by Hydrameda)

* Create the 32K tag, for example:
  ```bash
  printf 'FROM qwen2.5-coder:3b
PARAMETER num_ctx 32768
' > /tmp/Modelfile.32k && ollama create qwen2.5-coder-3b-32k -f /tmp/Modelfile.32k
  ```
* Approve running the single live smoke test.

## 9. Implementation status (v1, 2026-12-26)

Implemented:
* `code_engine/opencode_adapter.py`: `AdapterConfig`, `OpenCodeAdapter`, `ModelForwarder`, `check_model_context`
* `code_engine/opencode_sandbox_launcher.py`
* the `graph.py` wiring behind `HYDRAMEDA_CODER_BACKEND=opencode`

Tests: `tests/test_opencode_adapter.py` and `tests/test_opencode_graph.py`, using `tests/fakes/fake_opencode.py` and a fake local model, so there's no model spend. They cover plan tests 1–18 except 13's live variant.

Deviations from the sections above, made during implementation:
* **The config is not written into staging** (contrary to §2.3). The workdir is writable by OpenCode, so the config is mounted read-only at `/run/hydrameda/opencode.json` and passed with `OPENCODE_CONFIG`, plus `OPENCODE_DISABLE_PROJECT_CONFIG=1`. This was verified with `opencode debug config`: a planted `/work/opencode.json` or `/work/.opencode/` is ignored with the flag and loaded without it.
* **New status `MODEL_UNAVAILABLE`** for "model endpoint unreachable" and "context policy violated". It is kept separate from `SANDBOX_UNAVAILABLE` so the operator knows what to fix.
* **New edge `route_after_code_builder`.** A failed generation goes to `consolidator` instead of verifying an unchanged worktree, as recommended in §2.5.
* **The context check reads Ollama `/api/show`** (metadata only) rather than `ollama show`, so it works through the same fixed loopback upstream.
* **Any refused path rejects the whole run.** That includes files OpenCode might create for housekeeping inside `/work`; if the live smoke test shows such files, they need an explicit, reviewed exception.

Verified behaviour (mutation check): replacing `--unshare-all` with `--unshare-all --share-net` makes the preflight see 8 host interfaces and refuse with `SANDBOX_UNAVAILABLE`, before the model receives any request.

### Live smoke test (2026-12-26, approved, local Ollama only)

`scripts/opencode_live_smoke.py`, real `/usr/bin/opencode` v2.5.1, model `qwen2.5-coder-3b-32k` (created from `qwen2.5-coder:3b` with `PARAMETER num_ctx 32768`), one run:

| Check | Result |
|---|---|
| Context policy | 32K tag **accepted**; the 64K tag is **refused** (`num_ctx 64000 > 32768`) when checked against the real Ollama |
| Preflight with the real binary | **passed**: no extra read-only paths needed beyond `/usr` and `/etc/{passwd,group,nsswitch.conf,localtime}` |
| Model traffic | 3 requests through the forwarder (`GET /v1/models`, 2× `POST /v1/chat/completions`), all 200; 3,755 input / 129 output tokens; cost 0 |
| OpenCode exit | 0 after 87 s |
| Adapter verdict | **`NO_CHANGES`** (correct): no files were written, and the task repo was untouched |
| Root cause | The 3B model emitted its `write` tool calls as **plain text in a ```json fence**, not as structured tool calls. Ollama therefore did not parse them, and OpenCode never ran the tool. Its proposed test also lacked `from module import add`. This is a model tool-calling limitation, not an adapter defect |

Conclusion: the integration path works end to end with the real binary and a local model, and the adapter does not mistake "exit 0 + confident text" for success. `qwen2.5-coder:3b` is **not** a usable OpenCode coding model. A local model with reliable structured tool calling is needed, and a further live run needs operator approval.

