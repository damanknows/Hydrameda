#!/usr/bin/env python3
"""Manual live smoke test for the OpenCode adapter: real /usr/bin/opencode + LOCAL Ollama only.

Not part of the pytest suite (it runs a real local model). It creates a throwaway git repo,
runs the adapter once, and prints a JSON summary. Nothing outside the throwaway repo and the
adapter's own temp dir is written. The upstream is forced to loopback by AdapterConfig.

Usage:
  .venv/bin/python scripts/opencode_live_smoke.py [--model qwen2.5-coder-3b-32k] [--timeout 600]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from code_engine.opencode_adapter import AdapterConfig, OpenCodeAdapter, OpenCodeRequest  # noqa: E402

PROMPT = (
    "In the current directory, create module.py containing a function add(a: int, b: int) -> int "
    "that returns a + b, and create test_module.py with one pytest test for add. "
    "Only create these two files. Do not run any commands."
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5-coder-3b-32k")
    ap.add_argument("--timeout", type=float, default=600.0)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="oc-smoke-") as td:
        repo = Path(td) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "README.md").write_text("smoke test repo\n")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=s@s", "-c", "user.name=s",
                        "commit", "-q", "-m", "base"], check=True)
        cfg = AdapterConfig(model_tag=args.model, timeout_s=args.timeout)
        res = OpenCodeAdapter(cfg).run(OpenCodeRequest(task_id="oc-smoke", base_worktree=repo, prompt=PROMPT))
        summary = {
            "status": res.status, "detail": res.detail, "exit_code": res.exit_code,
            "duration_s": res.duration_s, "files": {c["file_path"]: c["proposed_content"] for c in res.changes},
            "rejected_paths": res.rejected_paths, "agent_claims": res.agent_claims,
            "model_log": res.model_log, "stderr_tail": res.stderr_tail[-3000:],
            "stdout_tail": res.stdout_tail[-3000:],
            "worktree_untouched": sorted(p.name for p in repo.iterdir() if p.name != ".git") == ["README.md"],
        }
        print(json.dumps(summary, indent=2))
        return 0 if res.status == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
