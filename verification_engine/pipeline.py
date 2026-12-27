"""Independent Verification Pipeline executing the required deterministic checks."""
import base64
import json
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path, PurePosixPath

from code_engine.import_shadowing import ShadowChecker
from code_engine.patch_validator import (
    HARNESS_CONTROL_FILES,
    HARNESS_CONTROL_SUFFIXES,
    SAFE_PATH_COMPONENT,
)
from verification_engine.models import CheckName, CheckResult, CheckStatus, VerificationReport
from verification_engine.sandbox_runner import SandboxRunner
from verification_engine.static_checks import (
    run_ast_structural_check,
    run_dependency_security_check,
    run_import_resolution_check,
    run_syntax_check,
    run_test_integrity_check,
)

# ----------------------------------------------------------------------------------------------- #
# Tamper resistance (docs/TAMPER_PROTOCOL.md). Generated code controls its own files, so tool
# suppressions in those files are neutralised and the pytest result is taken from a guard plugin
# instead of the exit code alone.
# ----------------------------------------------------------------------------------------------- #

# Runs inside the sandbox before mypy, on the throwaway /tmp/work copy only: blanks `# type: ignore`
# and `# mypy: ...` comments (real comment tokens only) so generated code cannot silence mypy.
_STRIP_MYPY_SUPPRESSIONS = r"""
import io, pathlib, re, tokenize
pat = re.compile(r"#\s*(type:\s*ignore|mypy\s*:)", re.I)
for p in pathlib.Path("/tmp/work").rglob("*.py"):
    try:
        src = p.read_text(encoding="utf-8")
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (OSError, SyntaxError, tokenize.TokenError, UnicodeDecodeError):
        continue
    lines = src.splitlines(keepends=True)
    hit = False
    for t in toks:
        if t.type == tokenize.COMMENT and pat.match(t.string):
            (r, c0), (_, c1) = t.start, t.end
            lines[r - 1] = lines[r - 1][:c0] + " " * (c1 - c0) + lines[r - 1][c1:]
            hit = True
    if hit:
        p.write_text("".join(lines), encoding="utf-8")
"""

# Runs pytest in-process with a guard plugin that reports what actually happened. The host accepts
# the run only if the nonce-tagged summary is present (so os._exit / killed runs fail), at least one
# test passed, and nothing failed, errored, was skipped or xfailed.
_PYTEST_GUARD = r"""
import json, sys
import pytest
nonce, args = sys.argv[1], sys.argv[2:]
class _Guard:
    def __init__(self):
        self.c = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "xfailed": 0, "xpassed": 0}
    def pytest_collectreport(self, report):
        if report.failed:
            self.c["errors"] += 1
        elif report.skipped:
            self.c["skipped"] += 1
    def pytest_runtest_logreport(self, report):
        if hasattr(report, "wasxfail"):
            self.c["xpassed" if report.passed else "xfailed"] += 1
        elif report.when == "call":
            key = "passed" if report.passed else "failed" if report.failed else "skipped"
            self.c[key] += 1
        elif report.failed:
            self.c["errors"] += 1
        elif report.skipped:
            self.c["skipped"] += 1
    def pytest_sessionfinish(self, session, exitstatus):
        sys.stdout.write("\nHM-PYTEST-RESULT %s %s %d\n" % (nonce, json.dumps(self.c), int(exitstatus)))
        sys.stdout.flush()
sys.exit(int(pytest.main(args, plugins=[_Guard()])))
"""


def _py_inline(script: str) -> str:
    """A `python -c` invocation of `script`, safe to embed in the sandbox shell command."""
    b64 = base64.b64encode(script.encode()).decode()
    return f"python -c \"import base64;exec(base64.b64decode('{b64}'))\""


def _py_targets(target_files: list[str] | None) -> str:
    """Sandbox paths of the targeted Python files only (non-Python files are not linted)."""
    py = [t for t in (target_files or []) if t.endswith(".py")]
    return " ".join(_sandbox_path(t) for t in py)


_GUARD_LINE = re.compile(r"^HM-PYTEST-RESULT ([0-9a-f]+) (\{.*\}) (-?\d+)$")


def evaluate_pytest_guard(res: CheckResult, nonce: str) -> CheckResult:
    """Accepts a pytest run only on the guard's evidence (see _PYTEST_GUARD). Fails closed."""
    if res.status != CheckStatus.PASSED:
        return res
    found = None
    for line in (res.stdout or "").splitlines():
        m = _GUARD_LINE.match(line.strip())
        if m and m.group(1) == nonce:
            found = m
    problem = None
    counts: dict[str, int] = {}
    if found is None:
        problem = "pytest guard summary missing: the test process exited before pytest finished"
    else:
        try:
            counts = json.loads(found.group(2))
            status_code = int(found.group(3))
        except (ValueError, json.JSONDecodeError):
            problem = "pytest guard summary unreadable"
        else:
            if status_code != 0:
                problem = f"pytest reported exit status {status_code}"
            elif counts.get("passed", 0) < 1:
                problem = "no test passed"
            else:
                bad = {k: v for k, v in counts.items() if k != "passed" and v}
                if bad:
                    problem = f"tests did not all run and pass: {bad}"
    if problem is None:
        res.metadata = {**(res.metadata or {}), "pytest_counts": counts}
        return res
    return CheckResult(
        name=res.name, status=CheckStatus.FAILED, exit_code=res.exit_code or 1,
        stdout=res.stdout, stderr=res.stderr, duration_ms=res.duration_ms,
        diagnostic=f"Pytest result rejected: {problem}.",
        metadata={**(res.metadata or {}), "pytest_guard": problem, "pytest_counts": counts},
    )


def _unsafe_target_files(target_files: list[str] | None) -> list[str]:
    """Returns target paths that are not safe to pass to the sandbox shell (fail closed).

    Uses the same component allowlist and harness-control denylist as the patch boundary,
    because target paths are interpolated into the sandbox shell command.
    """
    unsafe: list[str] = []
    for t in target_files or []:
        if not isinstance(t, str) or not t.strip():
            unsafe.append(repr(t))
            continue
        parts = PurePosixPath(t).parts
        if t.startswith("/") or not parts or any(
            part == ".." or not SAFE_PATH_COMPONENT.match(part) for part in parts
        ):
            unsafe.append(t)
            continue
        base = parts[-1].lower()
        if base in HARNESS_CONTROL_FILES or base.endswith(HARNESS_CONTROL_SUFFIXES):
            unsafe.append(t)
    return unsafe


def _new_files_in_worktree(wt: Path) -> list[str]:
    """Untracked and added-vs-HEAD files in a git worktree ([] when not a git work tree)."""
    out: list[str] = []
    for cmd in (["ls-files", "--others", "--exclude-standard"],
                ["diff", "--name-only", "--diff-filter=A", "HEAD"]):
        try:
            res = subprocess.run(["git", "-C", str(wt), *cmd], capture_output=True, text=True,
                                 check=False, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if res.returncode == 0:
            out.extend(line for line in res.stdout.splitlines() if line)
    return out


def _sandbox_path(rel: str) -> str:
    """Maps a validated relative path to a shell-quoted path inside the sandbox copy."""
    return shlex.quote(f"/tmp/work/{PurePosixPath(rel).as_posix()}")


class VerificationPipeline:
    """Orchestrates independent, deterministic verification across all 8 checks."""

    def __init__(self, sandbox_runner: SandboxRunner | None = None):
        self.runner = sandbox_runner or SandboxRunner()

    def run_all_checks(
        self,
        worktree_path: Path,
        task_id: str = "task-verify",
        target_files: list[str] | None = None,
        fail_fast: bool = False
    ) -> VerificationReport:
        """Executes all 8 deterministic verification checks in strict order."""
        total_start = time.perf_counter()
        checks: dict[str, CheckResult] = {}
        wt = Path(worktree_path).resolve()

        # Phase 0: Refuse unsafe target paths before anything reaches a shell (fail closed)
        unsafe = _unsafe_target_files(target_files)
        if unsafe:
            checks[CheckName.AST_STRUCTURE.value] = CheckResult(
                name=CheckName.AST_STRUCTURE.value,
                status=CheckStatus.FAILED,
                exit_code=126,
                stderr=f"Unsafe target file path(s) rejected: {unsafe}",
                diagnostic=(
                    "Verification refused: target file paths contain characters outside "
                    f"[A-Za-z0-9_.-] or traversal components: {unsafe}"
                ),
            )
            return self._build_report(task_id, checks, total_start)

        # Phase 0b: Refuse import shadowing before any code runs (same policy as PatchValidator).
        # Covers target files and every file that is new relative to the worktree's HEAD.
        candidates = sorted(set(target_files or []) | set(_new_files_in_worktree(wt)))
        shadow = ShadowChecker.for_repo(wt).check_paths(candidates) if candidates else []
        if shadow:
            detail = "; ".join(str(v) for v in shadow)
            checks[CheckName.AST_STRUCTURE.value] = CheckResult(
                name=CheckName.AST_STRUCTURE.value,
                status=CheckStatus.FAILED,
                exit_code=126,
                stderr=f"Import shadowing rejected: {detail}",
                diagnostic=f"Verification refused: generated files shadow real modules: {detail}",
                metadata={"rejection": "import_shadowing",
                          "violations": [v.__dict__ for v in shadow]},
            )
            return self._build_report(task_id, checks, total_start)

        # Phase 1: Local Static & AST Checks
        # 1. Syntax Validation
        res_syntax = run_syntax_check(wt, target_files=target_files)
        checks[CheckName.SYNTAX.value] = res_syntax
        if fail_fast and res_syntax.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 2. AST & Structural Validation
        res_ast = run_ast_structural_check(wt, target_files=target_files)
        checks[CheckName.AST_STRUCTURE.value] = res_ast
        if fail_fast and res_ast.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 3. Import Resolution
        res_import = run_import_resolution_check(wt, target_files=target_files)
        checks[CheckName.IMPORT_RESOLUTION.value] = res_import
        if fail_fast and res_import.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 3b. Test integrity (static): no plugin/hook loading, real assertions, no swallowed failures
        res_integrity = run_test_integrity_check(wt, target_files=target_files)
        checks[CheckName.TEST_INTEGRITY.value] = res_integrity
        if fail_fast and res_integrity.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # Format scoped target arguments if target_files provided (Python files only)
        target_args = _py_targets(target_files)

        # Phase 2: Secure Sandbox Static Analysis & Security Scans
        # 4. Ruff
        ruff_target = target_args if target_args else "/tmp/work"
        # --isolated: ignore any config file; --ignore-noqa: generated `# noqa` cannot hide findings
        ruff_cmd = (f"ruff check --isolated --ignore-noqa --select E9,F63,F7,F82 "
                    f"--cache-dir /tmp/ruff_cache {ruff_target}")
        res_ruff = self.runner.run_tool_check(wt, ruff_cmd, CheckName.RUFF)
        checks[CheckName.RUFF.value] = res_ruff
        if fail_fast and res_ruff.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 5. Mypy
        mypy_target = target_args if target_args else "/tmp/work"
        # Suppression comments are blanked in the sandbox copy first, so they cannot hide errors
        mypy_cmd = (f"{_py_inline(_STRIP_MYPY_SUPPRESSIONS)} && "
                    f"mypy --ignore-missing-imports --cache-dir /tmp/mypy_cache {mypy_target}")
        res_mypy = self.runner.run_tool_check(wt, mypy_cmd, CheckName.MYPY)
        checks[CheckName.MYPY.value] = res_mypy
        if fail_fast and res_mypy.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 6. Bandit SAST Security Scan
        non_test_targets = [
            _sandbox_path(t) for t in (target_files or [])
            if t.endswith(".py")
            and not Path(t).name.startswith("test_") and not Path(t).name.endswith("_test.py")
        ]
        if target_files and not non_test_targets and any(t.endswith(".py") for t in target_files):
            res_bandit = CheckResult(
                name=CheckName.BANDIT.value,
                status=CheckStatus.PASSED,
                exit_code=0,
                stdout="Bandit skipped for test-only targets.",
                duration_ms=0.0
            )
        else:
            bandit_target = " ".join(non_test_targets) if non_test_targets else "-r /tmp/work -x '*/test_*.py,*/*_test.py'"
            bandit_cmd = (
                "if command -v bandit >/dev/null 2>&1; then "
                f"bandit -q {bandit_target} -s B101,B105,B106,B107 && "
                # Second pass: `# nosec` may silence LOW findings only, never MEDIUM or HIGH ones
                f"bandit -q --ignore-nosec -ll {bandit_target} -s B101,B105,B106,B107; "
                "else echo 'Bandit not installed'; exit 1; fi"
            )
            res_bandit = self.runner.run_tool_check(wt, bandit_cmd, CheckName.BANDIT)
        checks[CheckName.BANDIT.value] = res_bandit
        if fail_fast and res_bandit.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # Phase 3: Sandboxed Execution & Testing
        # 7. Pytest
        test_targets = [
            _sandbox_path(t) for t in (target_files or [])
            if Path(t).name.startswith("test_") or Path(t).name.endswith("_test.py")
        ]
        pytest_target = " ".join(test_targets) if test_targets else "/tmp/work"
        nonce = secrets.token_hex(16)
        pytest_cmd = ("PYTEST_ADDOPTS= PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "
                      f"{_py_inline(_PYTEST_GUARD)} {nonce} "
                      f"-v --tb=short -o cache_dir=/tmp/pytest_cache {pytest_target}")
        res_pytest = evaluate_pytest_guard(
            self.runner.run_tool_check(wt, pytest_cmd, CheckName.PYTEST), nonce)
        checks[CheckName.PYTEST.value] = res_pytest
        if fail_fast and res_pytest.status == CheckStatus.FAILED:
            return self._build_report(task_id, checks, total_start)

        # 8. Dependency / Security Checks
        res_dep = run_dependency_security_check(wt, target_files=target_files)
        checks[CheckName.DEPENDENCY_SECURITY.value] = res_dep

        return self._build_report(task_id, checks, total_start)

    def _build_report(
        self,
        task_id: str,
        checks: dict[str, CheckResult],
        total_start: float
    ) -> VerificationReport:
        total_duration = (time.perf_counter() - total_start) * 1000.0

        failed_checks = [k for k, v in checks.items() if v.status == CheckStatus.FAILED]
        skipped_checks = [k for k, v in checks.items() if v.status == CheckStatus.SKIPPED]

        # Strict Rule: Do not treat skipped checks as successful.
        # Pass requires 0 failed and 0 skipped checks among executed checks.
        is_passed = (len(failed_checks) == 0 and len(skipped_checks) == 0 and len(checks) > 0)
        overall_status = "passed" if is_passed else "failed"

        summary_lines = [
            f"# Verification Report for Task: {task_id}",
            f"- Overall Status: **{overall_status.upper()}**",
            f"- Total Duration: {total_duration:.2f} ms",
            "## Check Breakdown:"
        ]
        for name, res in checks.items():
            icon = {
                CheckStatus.PASSED: "✅",
                CheckStatus.FAILED: "❌",
                CheckStatus.SKIPPED: "⏭️",
                CheckStatus.NOT_APPLICABLE: "⚪"
            }.get(res.status, "•")
            summary_lines.append(f"  {icon} **{name}**: {res.status.value.upper()} ({res.duration_ms:.1f} ms)")

        summary = "\n".join(summary_lines)

        # Synthesize actionable failure diagnostics
        diagnostics = {}
        if not is_passed:
            primary_fail_name = failed_checks[0] if failed_checks else (skipped_checks[0] if skipped_checks else "unknown")
            primary_res = checks.get(primary_fail_name)
            raw_diag = primary_res.diagnostic if primary_res else "Verification failed"

            # Prioritize Docker / container infrastructure errors over code categories
            infra_causes = {
                name: res.metadata["infra_cause"]
                for name, res in checks.items()
                if res.status == CheckStatus.FAILED and isinstance(res.metadata, dict) and res.metadata.get("infra_cause")
            }
            cleanup_failures = {
                name: res.metadata.get("cleanup_error")
                for name, res in checks.items()
                if isinstance(res.metadata, dict) and res.metadata.get("cleanup_status") == "failed"
            }

            failing_tests: list[str] = []
            if infra_causes:
                infra_check_name = next(iter(infra_causes))
                infra_res = checks[infra_check_name]
                infra_cause = infra_causes[infra_check_name]
                cat = "INFRASTRUCTURE_ERROR"
                primary_fail_name = infra_check_name
                raw_diag = (infra_res.diagnostic if infra_res else None) or raw_diag
                guidance = (
                    f"Docker verifier infrastructure error ({infra_cause}). "
                    "Verify Docker daemon health, hydrameda-verifier:latest image, and container permissions."
                )
            else:
                # Categorize failure for error_analyzer and repair_agent
                category_map = {
                    CheckName.SYNTAX.value: "SYNTAX_ERROR",
                    CheckName.AST_STRUCTURE.value: "SECURITY_ERROR",
                    CheckName.IMPORT_RESOLUTION.value: "IMPORT_ERROR",
                    CheckName.RUFF.value: "SYNTAX_ERROR",
                    CheckName.MYPY.value: "TYPE_ERROR",
                    CheckName.BANDIT.value: "SECURITY_ERROR",
                    CheckName.PYTEST.value: "ASSERTION_FAILURE",
                    CheckName.DEPENDENCY_SECURITY.value: "SECURITY_ERROR"
                }
                cat = category_map.get(primary_fail_name, "RUNTIME_ERROR")

                # Extract failing pytest test function names if applicable
                if primary_fail_name == CheckName.PYTEST.value and primary_res:
                    failing_tests = re.findall(r"FAILED\s+[^\s:]+::([a-zA-Z0-9_]+)", primary_res.stdout or primary_res.stderr)

                guidance_map = {
                    "SYNTAX_ERROR": "Fix syntax/indentation errors. Validate proper colon usage and matching parentheses.",
                    "IMPORT_ERROR": "Ensure all imported symbols exist in module.py and are exported. Use standard library modules only.",
                    "TYPE_ERROR": "Ensure return types and parameter annotations match mypy strict checking.",
                    "SECURITY_ERROR": "Eliminate forbidden functions (eval/exec) and hardcoded secrets.",
                    "ASSERTION_FAILURE": "Carefully trace logic and boundary conditions asserted in the failing unit tests.",
                    "RUNTIME_ERROR": "Inspect traceback carefully and eliminate unexpected exceptions."
                }
                guidance = guidance_map.get(cat, "Resolve verification errors while preserving working code.")
                infra_cause = None

            diagnostics = {
                "failed_check": primary_fail_name,
                "category": cat,
                "diagnostic": raw_diag,
                "failing_tests": failing_tests,
                "actionable_guidance": guidance,
                "failed_checks_list": failed_checks,
                "skipped_checks_list": skipped_checks,
                "infra_cause": infra_cause,
                "cleanup_failures": cleanup_failures,
            }

        return VerificationReport(
            task_id=task_id,
            overall_status=overall_status,
            checks=checks,
            total_duration_ms=total_duration,
            summary=summary,
            failure_diagnostics=diagnostics,
            sandbox_config=self.runner.config.to_dict()
        )

