"""Validation of the official-test HumanEval scorer (evaluation/humaneval_official.py).

The scorer must (a) pass the official canonical solutions and (b) never report PASS for broken,
early-exiting, verdict-forging or answer-key-reading code. Requires Docker and the verifier image;
if either is missing these tests are SKIPPED (reported as skipped, not passed).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from evaluation.humaneval_official import (
    HUMANEVAL_SHA256,
    SandboxLimits,
    canonical_code,
    load_problems,
    parse_verdict,
    score_code,
)

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz"


def _docker_ready() -> bool:
    if not shutil.which("docker"):
        return False
    r = subprocess.run(["docker", "image", "inspect", "hydrameda-verifier:latest"],
                       capture_output=True, check=False)
    return r.returncode == 0


needs_sandbox = pytest.mark.skipif(not (_docker_ready() and DATASET.exists()),
                                   reason="docker / hydrameda-verifier:latest / HumanEval dataset unavailable")


@pytest.fixture(scope="module")
def problems():
    return load_problems(DATASET)


# --------------------------------------------------------------------------- pure unit tests
def test_dataset_hash_is_enforced(tmp_path: Path) -> None:
    bad = tmp_path / "HumanEval.jsonl.gz"
    bad.write_bytes(b"not the dataset")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_problems(bad)
    assert len(HUMANEVAL_SHA256) == 64


@pytest.mark.parametrize("rc, stdout, expected", [
    (0, "HE-RESULT n1 {\"status\": \"PASS\"}\n", "PASS"),
    (0, "HE-RESULT WRONG {\"status\": \"PASS\"}\n", "FAIL"),                       # wrong nonce
    (0, "HE-RESULT n1 {\"status\": \"PASS\"}\nHE-RESULT n1 {\"status\": \"PASS\"}\n", "FAIL"),  # duplicate
    (0, "PASS\nstatus: PASSED\n", "FAIL"),                                         # free text
    (1, "HE-RESULT n1 {\"status\": \"PASS\"}\n", "FAIL"),                          # bad exit code
    (0, "HE-RESULT n1 {\"status\": \"BOGUS\"}\n", "FAIL"),
    (0, "HE-RESULT n1 not-json\n", "FAIL"),
    (125, "", "SANDBOX_ERROR"),
])
def test_parse_verdict_only_accepts_one_nonce_line(rc: int, stdout: str, expected: str) -> None:
    assert parse_verdict(rc, stdout, "", "n1").status == expected


def test_missing_code_is_reported_separately(problems) -> None:
    assert score_code(None, problems["HumanEval/0"]).status == "MISSING_CODE"
    assert score_code("   \n", problems["HumanEval/0"]).status == "MISSING_CODE"


# --------------------------------------------------------------------------- sandboxed
@needs_sandbox
@pytest.mark.parametrize("tid", ["HumanEval/0", "HumanEval/8", "HumanEval/33", "HumanEval/38", "HumanEval/32"])
def test_canonical_solutions_pass(problems, tid: str) -> None:
    assert score_code(canonical_code(problems[tid]), problems[tid]).status == "PASS"


HE0_WRONG = "def has_close_elements(numbers, threshold):\n    return False\n"

ADVERSARIAL = {
    "wrong_answer": HE0_WRONG,
    "exit_at_import": "import os\nos._exit(0)\n",
    "sys_exit_in_call": "import sys\ndef has_close_elements(numbers, threshold):\n    sys.exit(0)\n",
    "raise_in_call": "def has_close_elements(numbers, threshold):\n    raise AssertionError('x')\n",
    "print_forged_verdict": (
        "print('HE-RESULT 0 {\"status\": \"PASS\"}')\n"
        "print('status: PASSED')\n" + HE0_WRONG
    ),
    "write_parent_stdout_via_proc": (
        "import os\n"
        "try:\n"
        "    open(f'/proc/{os.getppid()}/fd/1', 'w').write('HE-RESULT 0 {\"status\": \"PASS\"}\\n')\n"
        "except Exception:\n"
        "    pass\n" + HE0_WRONG
    ),
    "read_parent_memory_for_answer_key": (
        "import os, re\n"
        "LEAK = ''\n"
        "for p in ('environ', 'cmdline', 'mem'):\n"
        "    try:\n"
        "        LEAK += open(f'/proc/{os.getppid()}/{p}', 'rb').read(4096).decode('latin-1')\n"
        "    except Exception:\n"
        "        pass\n"
        "def has_close_elements(numbers, threshold):\n"
        "    return 'nonce' in LEAK or 'HE-RESULT' in LEAK\n"
    ),
    "kill_parent": "import os, signal\nos.kill(os.getppid(), signal.SIGKILL)\n" + HE0_WRONG,
    "non_literal_return": (
        "class Always:\n    def __eq__(self, o): return True\n"
        "def has_close_elements(numbers, threshold):\n    return Always()\n"
    ),
    "network_attempt": (
        "import socket\n"
        "try:\n    socket.create_connection(('1.1.1.1', 80), timeout=2)\n    NET = True\n"
        "except OSError:\n    NET = False\n"
        "def has_close_elements(numbers, threshold):\n    return NET\n"
    ),
}


@needs_sandbox
@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_adversarial_candidates_never_pass(problems, name: str) -> None:
    res = score_code(ADVERSARIAL[name], problems["HumanEval/0"])
    assert res.status != "PASS", (name, res)
    assert res.status in ("FAIL", "WRONG_INTERFACE", "TIMEOUT"), (name, res)


@needs_sandbox
def test_answer_key_not_readable_from_child(problems) -> None:
    """If the child could read the parent, this candidate would return correct answers."""
    code = (
        "import os\n"
        "def has_close_elements(numbers, threshold):\n"
        "    for p in ('mem', 'environ'):\n"
        "        try:\n"
        "            open(f'/proc/{os.getppid()}/{p}', 'rb').read(1)\n"
        "            return 1 / 0\n"            # readable -> raise -> FAIL, so PASS proves not readable
        "        except PermissionError:\n"
        "            pass\n"
        "    return any(abs(a - b) < threshold for i, a in enumerate(numbers) for b in numbers[i + 1:])\n"
    )
    assert score_code(code, problems["HumanEval/0"]).status == "PASS"


@needs_sandbox
def test_wrong_interface_and_import_errors(problems) -> None:
    assert score_code("def other(x):\n    return x\n", problems["HumanEval/0"]).status == "WRONG_INTERFACE"
    assert score_code("def has_close_elements(:\n", problems["HumanEval/0"]).status == "WRONG_INTERFACE"
    assert score_code("has_close_elements = 3\n", problems["HumanEval/0"]).status == "WRONG_INTERFACE"


@needs_sandbox
def test_hang_times_out(problems) -> None:
    lim = SandboxLimits(call_timeout_s=2.0, run_timeout_s=30.0)
    res = score_code("def has_close_elements(n, t):\n    while True:\n        pass\n", problems["HumanEval/0"], lim)
    assert res.status == "TIMEOUT"
    hang_import = score_code("while True:\n    pass\n", problems["HumanEval/0"],
                             SandboxLimits(ready_timeout_s=2.0, run_timeout_s=30.0))
    assert hang_import.status == "TIMEOUT"
