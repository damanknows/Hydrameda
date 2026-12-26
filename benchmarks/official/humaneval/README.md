# Official HumanEval dataset (vendored)

The scorer (`evaluation/humaneval_official.py`) loads `HumanEval.jsonl.gz` from this directory and
refuses to run if its SHA-256 differs.

| Field | Value |
|---|---|
| Source URL | https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz |
| Last upstream commit touching the file | `463c980b59e818ace59f6f9803cd92c749ceae61` (2021-07-08) |
| SHA-256 | `b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef` |
| Size | 44 877 bytes, 164 problems (gzip header: `human-eval-v2-20210705.jsonl`) |
| Downloaded | 2026-12-26 |

The file is committed unmodified, so the scorer tests run in fresh clones. It is third-party data
under the MIT License; the upstream license text is included next to it as `LICENSE`
(fetched from https://github.com/openai/human-eval/raw/master/LICENSE, SHA-256
`bcba3de214851cce46ed5af42d6698044616eeace887c3231bc7a20474ab639e`). The scorer refuses to load a file
whose SHA-256 differs from the value above.

To re-verify:

```bash
sha256sum benchmarks/official/humaneval/HumanEval.jsonl.gz
```
