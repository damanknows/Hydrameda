# Official HumanEval dataset (not committed)

The scorer (`evaluation/humaneval_official.py`) loads `HumanEval.jsonl.gz` from this directory and
refuses to run if its SHA-256 differs.

| Field | Value |
|---|---|
| Source URL | https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz |
| Last upstream commit touching the file | `463c980b59e818ace59f6f9803cd92c749ceae61` (2021-07-08) |
| SHA-256 | `b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef` |
| Size | 44 877 bytes, 164 problems (gzip header: `human-eval-v2-20210705.jsonl`) |
| Downloaded | 2026-12-26 |

The file is gitignored (third-party data; redistribution not reviewed). To restore it:

```bash
curl -sSfL --proto '=https' -o benchmarks/official/humaneval/HumanEval.jsonl.gz https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz
sha256sum benchmarks/official/humaneval/HumanEval.jsonl.gz
```
