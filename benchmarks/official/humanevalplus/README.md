# HumanEval+ dataset (EvalPlus, vendored) — secondary scorer

Same 164 problems as HumanEval with many more test inputs (EvalPlus, Liu et al. 2023). Used only as a
**secondary** score; the original HumanEval tests stay primary (`docs/EXPERIMENT_PROTOCOL.md`).

| Field | Value |
|---|---|
| Release | `v0.1.10` (published 2024-05-01), https://github.com/evalplus/humanevalplus_release/releases/tag/v0.1.10 |
| File | `HumanEvalPlus-OriginFmt.jsonl.gz` (original `check(candidate)` format, expected outputs embedded) |
| Source URL | https://github.com/evalplus/humanevalplus_release/releases/download/v0.1.10/HumanEvalPlus-OriginFmt.jsonl.gz |
| SHA-256 | `daa7661c8189924068069b0872a440b491edb60f8bdf431d5957adc88d18bae5` |
| Size | 1 350 689 bytes, 164 problems |
| License | Apache-2.0; text in `LICENSE`, from https://raw.githubusercontent.com/evalplus/humanevalplus_release/v0.1.10/LICENSE (SHA-256 `b0b08821a8c2b49e0f296b0b498c17d6e19b0439d1e4dd9cdb5f37712993c8a7`) |
| Downloaded | 2026-12-26 |

Committed unmodified. `evaluation/humaneval_official.py` (`HUMANEVAL_PLUS_SHA256`) refuses a file with a
different SHA-256. Differences from the original file: the `test` field (hundreds of inputs per problem) and
the prompt of `HumanEval/115`. Entry points are identical.

The tests import `numpy` for one `allclose` helper. The verifier image has no numpy, so the trusted runner
loads `evaluation/np_shim.py` in its own process (stricter than numpy: no broadcasting).

To re-verify:
```bash
sha256sum benchmarks/official/humanevalplus/HumanEvalPlus-OriginFmt.jsonl.gz
```
