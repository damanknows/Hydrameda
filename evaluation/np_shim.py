"""Minimal stdlib stand-in for the parts of numpy that HumanEval+ `check()` uses (trusted side only).

The EvalPlus OriginFmt tests (`HumanEvalPlus-OriginFmt.jsonl.gz`) import numpy for one helper:

    def assertion(out, exp, atol):
        exact_match = out == exp
        if atol == 0 and is_floats(exp): atol = 1e-6
        if not exact_match and atol != 0: assert np.allclose(out, exp, rtol=1e-07, atol=atol)
        else: assert exact_match

plus `isinstance(x, np.ndarray)` / `x.dtype == np.float64` in `is_floats`. The verifier image has no
numpy and installing it is not an approved download, so the trusted runner registers this module as
`numpy` in its own process only (the generated code runs in a separate child and never sees it).

`allclose` follows numpy's rule |a - b| <= atol + rtol * |b| elementwise, with equal_nan=False and
equal infinities treated as close. It is STRICTER than numpy in one way: no broadcasting. Shapes
must match exactly (numpy would accept e.g. a scalar against a list of equal values). Candidate
outputs reach the runner through ast.literal_eval, so they are never ndarrays.
"""
from __future__ import annotations

import math
from typing import Any

float64 = "float64"
float32 = "float32"


class ndarray:
    dtype: Any = None


def _num(x: Any) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise TypeError(f"allclose: non-numeric value {type(x).__name__}")
    return float(x)


def _close(a: Any, b: Any, rtol: float, atol: float) -> bool:
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple))) or len(a) != len(b):
            return False
        return all(_close(x, y, rtol, atol) for x, y in zip(a, b))
    fa, fb = _num(a), _num(b)
    if math.isnan(fa) or math.isnan(fb):
        return False
    if math.isinf(fa) or math.isinf(fb):
        return fa == fb
    return abs(fa - fb) <= atol + rtol * abs(fb)


def allclose(a: Any, b: Any, rtol: float = 1e-05, atol: float = 1e-08, equal_nan: bool = False) -> bool:
    if equal_nan:
        raise NotImplementedError("equal_nan is not used by HumanEval+")
    return _close(a, b, rtol, atol)
