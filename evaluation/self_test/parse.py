"""Parsing model replies and turning test asserts into a check() (protocol sections 5 and 6)."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

MAX_ASSERTS = 10
SAFE_BUILTINS = frozenset(["abs", "len", "round", "sorted", "list", "tuple", "set", "dict", "str", "int", "float", "bool", "sum", "min", "max", "all", "any", "isinstance", "range", "reversed", "enumerate", "zip", "type"])
_ALLOWED_NODES = (
    ast.Module, ast.Assert, ast.Expr, ast.Compare, ast.Call, ast.Name, ast.Load, ast.Constant,
    ast.List, ast.Tuple, ast.Set, ast.Dict, ast.UnaryOp, ast.BinOp, ast.BoolOp, ast.IfExp,
    ast.Subscript, ast.Slice, ast.keyword,
    ast.USub, ast.UAdd, ast.Not, ast.Invert, ast.And, ast.Or,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn,
)
_BLOCK = re.compile(r"```[ \t]*(?:python|py|python3)?[ \t]*\n(.*?)(?:```|\Z)", re.DOTALL)


def extract_code(text: str) -> str:
    """Largest fenced block (an unclosed final block counts), else the raw text."""
    blocks = _BLOCK.findall(text or "")
    return (max(blocks, key=len) if blocks else (text or "")).strip("\n") + "\n"


@dataclass
class SolutionParse:
    code: str
    model_failure: str | None  # None, "cut_off" or "syntax_error: ..."


def parse_solution(reply: str, done_reason: str | None) -> SolutionParse:
    code = extract_code(reply)
    if done_reason == "length":
        return SolutionParse(code, "cut_off")
    try:
        ast.parse(code)
    except SyntaxError as e:
        return SolutionParse(code, f"syntax_error: {e.msg} (line {e.lineno})")
    if not code.strip():
        return SolutionParse(code, "syntax_error: empty")
    return SolutionParse(code, None)


def candidate_module(prompt: str, solution_code: str) -> str:
    """Official prompt (imports, helpers, stub) followed by the model's code, whose def replaces the stub."""
    return prompt.rstrip("\n") + "\n\n\n" + solution_code


def assert_problem(line: str, entry_point: str) -> str | None:
    """None if `line` is a valid restricted single-line assert, else the reason it is not."""
    try:
        tree = ast.parse(line)
    except SyntaxError:
        return "syntax"
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assert):
        return "not a single assert"
    calls_entry = False
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            return f"disallowed {type(node).__name__}"
        if isinstance(node, ast.Name) and node.id != entry_point and node.id not in SAFE_BUILTINS:
            return f"name {node.id}"
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                return "call target"
            if node.func.id == entry_point:
                calls_entry = True
    return None if calls_entry else "does not call the function"


@dataclass
class TestsParse:
    asserts: list[str] = field(default_factory=list)
    invalid: list[tuple[str, str]] = field(default_factory=list)  # (line, reason)
    other_lines: int = 0
    cut_off: bool = False

    @property
    def no_verdict(self) -> bool:
        return self.cut_off or not self.asserts


def parse_tests(reply: str, done_reason: str | None, entry_point: str) -> TestsParse:
    out = TestsParse(cut_off=done_reason == "length")
    for raw in extract_code(reply).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not re.match(r"assert\b", line):
            out.other_lines += 1
            continue
        why = assert_problem(line, entry_point)
        if why is None and len(out.asserts) < MAX_ASSERTS:
            out.asserts.append(line)
        elif why is not None:
            out.invalid.append((line[:200], why))
    return out


def check_source(asserts: list[str]) -> str:
    """The suite as a check(); the runner binds the entry-point name to the sandboxed candidate."""
    if not asserts:
        raise ValueError("no asserts: NO_VERDICT, nothing to run")
    return "def check(candidate):\n" + "".join(f"    {a}\n" for a in asserts)


def verdict(parsed: TestsParse, score_status: str | None) -> str:
    """ACCEPT / REJECT / NO_VERDICT from the parse and the trusted runner's status."""
    if parsed.no_verdict:
        return "NO_VERDICT"
    if score_status == "PASS":
        return "ACCEPT"
    if score_status in ("FAIL", "TIMEOUT", "WRONG_INTERFACE"):
        return "REJECT"
    raise ValueError(f"no verdict for score status {score_status!r} (infrastructure; re-score)")
