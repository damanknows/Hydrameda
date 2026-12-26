"""Secondary scorer: HumanEval+ (EvalPlus v0.1.10 OriginFmt) in the same trusted sandbox."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from evaluation import np_shim
from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_INVALID,
    HUMANEVAL_PLUS_SHA256,
    canonical_code,
    load_problems,
    plus_limits,
    score_code,
)
from tests.test_humaneval_scorer import ADVERSARIAL, needs_sandbox

ROOT = Path(__file__).resolve().parents[1]
PLUS = ROOT / "benchmarks" / "official" / "humanevalplus" / "HumanEvalPlus-OriginFmt.jsonl.gz"


@pytest.fixture(scope="module")
def plus():
    return load_problems(PLUS, HUMANEVAL_PLUS_SHA256)


def _score(code: str | None, problem: dict) -> str:
    return score_code(code, problem, plus_limits(), numpy_shim=True).status


def test_dataset_pinned(tmp_path: Path, plus) -> None:
    assert len(plus) == 164
    bad = tmp_path / "x.jsonl.gz"
    data = bytearray(PLUS.read_bytes())
    data[len(data) // 2] ^= 0xFF
    bad.write_bytes(bytes(data))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_problems(bad, HUMANEVAL_PLUS_SHA256)
    assert (PLUS.parent / "LICENSE").read_text().lstrip().startswith("Apache License")


# --------------------------------------------------------------------------- numpy shim
def test_shim_allclose_matches_numpy_rule() -> None:
    assert np_shim.allclose(1.0, 1.0 + 1e-7, rtol=1e-07, atol=1e-6)
    assert not np_shim.allclose(1.0, 1.1, rtol=1e-07, atol=1e-6)
    assert np_shim.allclose([1.0, (2.0, 3.0)], [1.0, (2.0, 3.0 + 1e-9)], rtol=1e-7, atol=1e-6)
    assert np_shim.allclose(math.inf, math.inf) and not np_shim.allclose(math.inf, -math.inf)
    assert not np_shim.allclose(math.nan, math.nan)


def test_shim_is_stricter_no_broadcasting_or_non_numbers() -> None:
    assert not np_shim.allclose(5.0, [5.0, 5.0])         # numpy would broadcast to True
    assert not np_shim.allclose([1.0], [1.0, 1.0])
    with pytest.raises(TypeError):
        np_shim.allclose("1.0", 1.0)
    with pytest.raises(TypeError):
        np_shim.allclose(True, 1.0)


# --------------------------------------------------------------------------- sandboxed
@needs_sandbox
@pytest.mark.parametrize("tid", ["HumanEval/0", "HumanEval/83", "HumanEval/100", "HumanEval/139",
                                 "HumanEval/19", "HumanEval/96", "HumanEval/133"])
def test_canonical_solutions_pass_plus(plus, tid: str) -> None:
    # /83, /139 need exact big ints; /100 needs >8 MB replies (see plus_limits()).
    assert _score(canonical_code(plus[tid]), plus[tid]) == "PASS"


@needs_sandbox
def test_known_invalid_problem_fails_even_canonically(plus) -> None:
    assert set(HUMANEVAL_PLUS_INVALID) == {"HumanEval/32"}
    assert _score(canonical_code(plus["HumanEval/32"]), plus["HumanEval/32"]) == "FAIL"


@needs_sandbox
@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_broken_and_adversarial_candidates_never_pass_plus(plus, name: str) -> None:
    assert _score(ADVERSARIAL[name], plus["HumanEval/0"]) != "PASS"


@needs_sandbox
def test_plus_catches_what_base_tests_miss(plus) -> None:
    # Memorises the 7 original HumanEval/0 asserts and answers False otherwise.
    weak = ("TRUE = {((1.0, 2.0, 3.9, 4.0, 5.0, 2.2), 0.3), ((1.0, 2.0, 5.9, 4.0, 5.0), 0.95),\n"
            "        ((1.0, 2.0, 3.0, 4.0, 5.0, 2.0), 0.1), ((1.1, 2.2, 3.1, 4.1, 5.1), 1.0)}\n"
            "def has_close_elements(numbers, threshold):\n"
            "    return (tuple(numbers), threshold) in TRUE\n")
    base = load_problems(ROOT / "benchmarks" / "official" / "humaneval" / "HumanEval.jsonl.gz")
    assert score_code(weak, base["HumanEval/0"]).status == "PASS"
    assert _score(weak, plus["HumanEval/0"]) == "FAIL"
