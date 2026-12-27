"""Fake model + verifier hooks for evaluation/bench_driver.py tests (no network, no spend).

Configuration is read from a JSON file next to this module (same stem, `.json`):
  {"log": "<path>",                     every call's kwargs are appended here (JSON lines)
   "code": {"<entry_point>": "<src>"},  module.py the fake 'coder' returns, keyed by entry point
   "fail": {"<entry_point>": "<ErrorClassName>"},   raise this on the coder call
   "verifier_exit": 0,                  fake deterministic verifier exit code
   "no_usage": false}
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from evaluation.bench_meter import Price

CFG = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
PRICE = Price("fake/model", 1.0, 2.0, 65_000, "test", "test")


def _entry(text: str) -> str | None:
    m = re.search(r"function `([A-Za-z_][A-Za-z0-9_]*)`", text)
    return m.group(1) if m else None


def completion(**kw: Any) -> Any:
    with open(CFG["log"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"model": kw.get("model"), "max_tokens": kw.get("max_tokens"),
                             "temperature": kw.get("temperature"), "messages": kw.get("messages")}) + "\n")
    text = "\n".join(str(m.get("content", "")) for m in kw.get("messages") or [])
    entry = _entry(text) or "unknown"
    if entry in CFG.get("fail", {}):
        raise type(CFG["fail"][entry], (Exception,), {})("simulated provider failure 429 rate limit")
    code = CFG.get("code", {}).get(entry, f"def {entry}(*a, **k):\n    return None\n")
    if "single ```python code block" in text:            # baseline prompt
        content = f"```python\n{code}```"
    elif kw.get("max_tokens") == 4096:                     # architect
        content = (f"# Technical Specification\n\nImplement the Python function `{entry}` in `module.py` "
                   f"exactly as specified by its signature and docstring.\n\n## Files\n- module.py\n"
                   f"- test_module.py (pytest tests for `{entry}`)\n")
    else:                                                  # coder / repairer
        content = (f'<file name="module.py">\n{code}</file>\n'
                   f'<file name="test_module.py">\nfrom module import {entry}\n\n\n'
                   f'def test_exists() -> None:\n    assert callable({entry})\n</file>\n')
    usage = None if CFG.get("no_usage") else SimpleNamespace(prompt_tokens=len(text) // 4 + 1,
                                                              completion_tokens=len(content) // 4 + 1)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=usage)


def verifier(state: dict[str, Any]) -> tuple[int, str]:
    code = int(CFG.get("verifier_exit", 0))
    return code, "1 passed" if code == 0 else "1 failed: AssertionError"
