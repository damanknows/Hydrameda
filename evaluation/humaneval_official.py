"""Official-test HumanEval scorer for saved generated code (host side).

Runs the OFFICIAL `check()` from openai/human-eval against saved code inside the Docker
verifier image with no network, dropped capabilities, read-only root, non-root user, pid,
memory and CPU limits, and a wall-clock timeout. The verdict comes only from the trusted
runner's nonce-tagged line (see evaluation/humaneval_runner.py), never from text the
generated code can print.

Statuses:
  PASS             official check() passed
  FAIL             an official assertion failed, the candidate raised/crashed/exited early,
                   or returned non-literal data
  WRONG_INTERFACE  entry point missing/not callable, or the module failed to import
  TIMEOUT          per-call or whole-run time limit exceeded
  MISSING_CODE     no saved module for this task/run
  SANDBOX_ERROR    infrastructure problem (docker/image); never counted as pass or fail
"""
from __future__ import annotations

import gzip
import hashlib
import json
import secrets
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

HUMANEVAL_URL = "https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz"
HUMANEVAL_SHA256 = "b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef"
HARNESS_DIR = Path(__file__).resolve().parent
RUNNER_FILES = ("humaneval_runner.py", "humaneval_child.py", "np_shim.py")

# Secondary scorer: HumanEval+ (EvalPlus), same 164 problems with many more test inputs.
# Original-format file so the same trusted runner executes its check(); see np_shim.py.
HUMANEVAL_PLUS_VERSION = "v0.1.10"
HUMANEVAL_PLUS_URL = ("https://github.com/evalplus/humanevalplus_release/releases/download/"
                      "v0.1.10/HumanEvalPlus-OriginFmt.jsonl.gz")
HUMANEVAL_PLUS_SHA256 = "daa7661c8189924068069b0872a440b491edb60f8bdf431d5957adc88d18bae5"
HUMANEVAL_PLUS_LICENSE = "Apache-2.0 (https://github.com/evalplus/humanevalplus_release/blob/v0.1.10/LICENSE)"
VERDICT_STATUSES = ("PASS", "FAIL", "WRONG_INTERFACE", "TIMEOUT", "MISSING_CODE", "SANDBOX_ERROR")


@dataclass
class SandboxLimits:
    image: str = "hydrameda-verifier:latest"
    user: str = "10001:10001"
    memory: str = "256m"
    cpus: str = "1.0"
    pids: int = 64
    call_timeout_s: float = 10.0
    ready_timeout_s: float = 20.0
    run_timeout_s: float = 90.0
    max_response_bytes: int = 8_000_000
    unlimited_int_digits: bool = False


@dataclass
class ScoreResult:
    status: str
    detail: str = ""
    calls: int = 0
    duration_s: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_problems(path: Path | str, expected_sha256: str = HUMANEVAL_SHA256) -> dict[str, dict[str, Any]]:
    """Loads HumanEval.jsonl.gz after verifying its SHA-256 (fail closed on mismatch)."""
    data = Path(path).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ValueError(f"HumanEval dataset SHA-256 mismatch: {digest} != {expected_sha256}")
    rows = [json.loads(line) for line in gzip.decompress(data).decode("utf-8").splitlines() if line.strip()]
    return {r["task_id"]: r for r in rows}


def plus_limits() -> SandboxLimits:
    """HumanEval+: same isolation; longer run, larger replies and memory, exact big ints.

    Needed by canonical solutions: /100 and /130 return >8 MB reprs, /83 and /139 return integers
    above Python's 4300-digit str limit (benchmarks/rescore/2026-12-26/canonical_validation_plus.json)."""
    return SandboxLimits(memory="1g", run_timeout_s=600.0, max_response_bytes=128_000_000,
                         unlimited_int_digits=True)


# Problems whose HumanEval+ check() fails for every solution, including the canonical one:
# HumanEval/32: `assert _poly(*candidate(*inp), inp) <= 0.0001` unpacks the float result.
# Scored as PLUS_INVALID (excluded from HumanEval+ counts), never as a candidate failure.
HUMANEVAL_PLUS_INVALID = {"HumanEval/32": "dataset check() unpacks a float result (_poly(*candidate(*inp), inp))"}


def score_code(code: str | None, problem: dict[str, Any], limits: SandboxLimits | None = None,
               numpy_shim: bool = False) -> ScoreResult:
    """Scores one candidate module source against one official problem.

    numpy_shim=True for HumanEval+ problems (their check() imports numpy; see np_shim.py)."""
    if code is None or not code.strip():
        return ScoreResult(status="MISSING_CODE", detail="no saved code")
    lim = limits or SandboxLimits()
    nonce = secrets.token_hex(16)
    work = Path(tempfile.mkdtemp(prefix="he-score-"))
    name = f"hydrameda-he-{uuid.uuid4().hex[:12]}"
    try:
        harness = work / "harness"
        cand = work / "cand"
        harness.mkdir()
        cand.mkdir()
        for f in RUNNER_FILES:
            shutil.copy2(HARNESS_DIR / f, harness / f)
        (cand / "candidate.py").write_text(code, encoding="utf-8")
        for p in (harness, cand):
            p.chmod(0o755)
        for p in list(harness.iterdir()) + list(cand.iterdir()):
            p.chmod(0o644)
        request = json.dumps({
            "nonce": nonce,
            "prompt": problem["prompt"],
            "test": problem["test"],
            "entry_point": problem["entry_point"],
            "candidate_path": "/cand/candidate.py",
            "call_timeout": lim.call_timeout_s,
            "ready_timeout": lim.ready_timeout_s,
            "numpy_shim": bool(numpy_shim),
            "max_response_bytes": lim.max_response_bytes,
            "unlimited_int_digits": lim.unlimited_int_digits,
        })
        cmd = [
            "docker", "run", "--rm", "-i", "--name", name,
            "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:size=16m,noexec",
            "--user", lim.user, "--memory", lim.memory, "--cpus", lim.cpus,
            "--pids-limit", str(lim.pids),
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-v", f"{harness}:/harness:ro", "-v", f"{cand}:/cand:ro",
            "--entrypoint", "python", lim.image, "-I", "-B", "/harness/humaneval_runner.py",
        ]
        try:
            proc = subprocess.run(cmd, input=request, capture_output=True, text=True,
                                  timeout=lim.run_timeout_s, check=False)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True, check=False, timeout=15)
            return ScoreResult(status="TIMEOUT", detail=f"run exceeded {lim.run_timeout_s}s")
        except (OSError, subprocess.SubprocessError) as e:
            return ScoreResult(status="SANDBOX_ERROR", detail=f"docker invocation failed: {e}")
        return parse_verdict(proc.returncode, proc.stdout, proc.stderr, nonce)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def parse_verdict(returncode: int, stdout: str, stderr: str, nonce: str) -> ScoreResult:
    """Accepts exactly one well-formed `HE-RESULT <nonce> <json>` line; anything else is not a pass."""
    if returncode in (125, 126, 127):
        return ScoreResult(status="SANDBOX_ERROR", detail=f"docker exit {returncode}: {stderr.strip()[-300:]}")
    prefix = f"HE-RESULT {nonce} "
    lines = [ln for ln in stdout.splitlines() if ln.startswith(prefix)]
    if len(lines) != 1:
        if "HE-FATAL" in stdout:
            return ScoreResult(status="SANDBOX_ERROR", detail="runner could not harden itself")
        return ScoreResult(status="FAIL", detail=f"no trusted verdict (exit {returncode}, {len(lines)} verdict lines)")
    try:
        payload = json.loads(lines[0][len(prefix):])
    except json.JSONDecodeError:
        return ScoreResult(status="FAIL", detail="malformed trusted verdict")
    status = payload.get("status")
    if status not in ("PASS", "FAIL", "WRONG_INTERFACE", "TIMEOUT"):
        return ScoreResult(status="FAIL", detail=f"unexpected verdict status {status!r}")
    if returncode != 0:
        return ScoreResult(status="FAIL", detail=f"runner exit {returncode} after verdict", raw=payload)
    return ScoreResult(status=status, detail=str(payload.get("detail", "")), calls=int(payload.get("calls", 0)),
                       duration_s=float(payload.get("duration_s", 0.0)), raw=payload)


def canonical_code(problem: dict[str, Any]) -> str:
    """The official reference implementation as a standalone module."""
    return problem["prompt"] + problem["canonical_solution"]
