"""Prompt templates (protocol sections 3 and 5). Frozen after development on the toy problems.

The builders take only the official prompt text, the entry-point name and (for tests B) the model's own
solution, so official tests, canonical solutions and scores cannot reach a prompt by construction.
"""
from __future__ import annotations

import hashlib

SOLUTION_TEMPLATE = (
    "Complete the following Python function so that it does what its docstring says.\n"
    "Reply with the complete function (and any imports or helpers it needs) in a single ```python code block.\n"
    "Do not include tests, examples or explanations.\n\n"
    "```python\n{prompt}```\n"
)

TESTS_TEMPLATE = (
    "Write tests for the Python function `{entry_point}` specified below.\n"
    "Write at most 10 test cases. Each test case must be a single-line Python assert statement that calls "
    "`{entry_point}` directly and compares its result with the expected value, for example:\n"
    "assert {entry_point}(...) == ...\n"
    "Reply with only the assert lines in a single ```python code block. Do not import anything and do not "
    "define functions.\n\n"
    "Specification:\n```python\n{prompt}```\n"
    "{solution_block}"
)

SOLUTION_BLOCK = "\nImplementation to test:\n```python\n{solution}```\n"


def _fence(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def solution_prompt(prompt: str) -> str:
    return SOLUTION_TEMPLATE.format(prompt=_fence(prompt))


def tests_prompt(prompt: str, entry_point: str, solution: str | None = None) -> str:
    """Tests A when solution is None, tests B otherwise. Identical except for the solution block."""
    block = SOLUTION_BLOCK.format(solution=_fence(solution)) if solution is not None else ""
    return TESTS_TEMPLATE.format(entry_point=entry_point, prompt=_fence(prompt), solution_block=block)


def prompt_version() -> str:
    """Hash of every template; recorded in the manifest so a run cannot mix prompt versions."""
    blob = f"{SOLUTION_TEMPLATE}\x00{TESTS_TEMPLATE}\x00{SOLUTION_BLOCK}"
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
