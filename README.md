# Hydrameda: Neuro-Symbolic Autonomous Coding & Security Verification Pipeline

![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)
![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-orange.svg)
![FastMCP](https://img.shields.io/badge/IDE_Bridge-FastMCP_2.0-green.svg)
![Security Gate](https://img.shields.io/badge/SAST-Bandit_%2B_Mypy_%2B_Ruff-red.svg)

> **Abstract:** Current Large Language Model (LLM) software agents frequently fail in autonomous multi-file code generation due to syntax drift, hallucinated symbol imports, and undetected security vulnerabilities. **Hydrameda** introduces a cyclic neuro-symbolic state machine that combines epistemic Retrieval-Augmented Generation (LanceDB + FastEmbed over an Obsidian Vault), structural Tree-sitter AST repository mapping, deterministic AST import healing, and a hardened Docker verification sandbox (`Ruff` + `Mypy` + `Bandit SAST` + `Pytest`): a non-root container (UID 10001) on a root-owned Docker daemon, not rootless Docker.

## 5-Stage System Architecture

1. **Node 1 (Epistemic Architect):** Queries Obsidian Vault via LanceDB hybrid search (`BAAI/bge-small-en-v1.5`) and extracts compressed Tree-sitter AST skeletons.
2. **Node 2 (Autonomous Coder & AST Healer):** Generates implementation and unit test suites, then runs a deterministic Python `ast` symbol healer to resolve missing stdlib and inter-module imports.
3. **Node 3 (Docker Sandbox Verifier):** Executes `ruff check`, `mypy`, `bandit`, and `pytest` inside a network-isolated, non-root container (`--network none --cap-drop ALL --read-only --security-opt no-new-privileges`, pids/memory/CPU limits). The Docker daemon runs as root, so this is container hardening, not rootless isolation. Routes tracebacks back to Node 2 for up to 3 self-healing retries.
4. **Node 4 (Memory Consolidator & Stage 4 FastMCP):** Commits verified code to an isolated Git worktree branch, writes a task report to the Obsidian vault (marked verified only for tasks that passed, were approved and committed; lessons taken from tasks are stored but do not yet reach later prompts, see [docs/MEMORY_PROTOCOL.md](https://github.com/damanknows/Hydrameda/blob/exp/memory/docs/MEMORY_PROTOCOL.md)), and exposes MCP tools to IDE clients (6 read-only tools by default; approval/merge/build tools only with `HYDRAMEDA_MCP_PROFILE=full`).
5. **Stage 5 (Hermes & n8n Voice Bridge):** Asynchronous webhook server (Port 5679) that dispatches builds and synthesizes spoken `.mp3` status reports via Edge-TTS.

## Evaluation status

No headline benchmark score is claimed. The earlier "26/30 (86.7%)" figure was **withdrawn on 2026-12-26**. It mixed three task sets, and two of them have no independent tests. Its passes were decided by the model's own tests, read from free-text output. Details: [docs/BENCHMARK_VALIDITY.md](docs/BENCHMARK_VALIDITY.md).

What has been measured with independent tests, by re-scoring saved code offline against the **official HumanEval tests** in the sandbox (`evaluation/`, results in `benchmarks/rescore/2026-12-26/`):

| Task set (30-task run, 2026-11-04) | Tasks | What was measured | Result |
|---|---|---|---|
| HumanEval/0–9 | 10 | Official `check()` on the saved final code (after ≤3 self-repair cycles) | 10/10 pass the official tests, **but the prompts contained those official tests**, so this is **not a valid HumanEval result** (`docs/BENCHMARK_VALIDITY.md` §7). A leak-free re-run is needed |
| SecurityEval CWE-020/022 prompts | 10 | Static analysis only (no official tests exist) | 8 produced code; 0 Bandit findings under all rules; 1 shadowed `flask` with a stub. **Correctness not established; needs manual review** |
| Custom repo tasks (formerly mislabelled "RepoBench") | 10 | The model's own tests only | 8/10 self-verified. **No independent result** |

Read these with care:
* The HumanEval sample is the first 10 problems only, so it says little about the full 164-problem benchmark.
* No official failures occurred, so the false-accept rate of Hydrameda's own verification is **unmeasured**, not zero.
* The full 164-task HumanEval and 121-task SecurityEval runs have no results on record.

## Quick Start CLI Commands

```bash
# Run an autonomous verified build
hydrameda --prompt 'Create a constant-time HMAC-SHA256 webhook verifier with pytest unit tests'

# List, inspect, or merge verified Git worktrees (Stage 4)
hydrameda-merge --list
hydrameda-merge <task-id> ./exported_modules module_name

# Trigger async webhook build with Edge-TTS voice report (Stage 5)
hydrameda-voice 'Create a sliding-window rate limiter with pytest unit tests'

# Run the multi-suite benchmark harness
~/hydrameda/.venv/bin/python ~/hydrameda/evaluate_benchmark.py --suite mini
```
