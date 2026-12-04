
#!/usr/bin/env bash
set -Eeuo pipefail

# Hydrameda reproducible empirical benchmark runner
# Usage:
#   ./scripts/run_empirical_benchmark.sh all
#   ./scripts/run_empirical_benchmark.sh mini
#   ./scripts/run_empirical_benchmark.sh humaneval
#   ./scripts/run_empirical_benchmark.sh securityeval
#   ./scripts/run_empirical_benchmark.sh repobench

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUITE="${1:-all}"
COOLDOWN="${COOLDOWN:-10}"

PYTHON="$ROOT/.venv/bin/python"
RUFF="$ROOT/.venv/bin/ruff"
MYPY="$ROOT/.venv/bin/mypy"
BENCHMARK="$ROOT/evaluate_benchmark.py"
CLI="$ROOT/scripts/hydrameda"

case "$SUITE" in
    mini)       DATASET="$ROOT/benchmarks/mini_sec_humaneval.jsonl" ;;
    humaneval)  DATASET="$ROOT/benchmarks/humaneval_full.jsonl" ;;
    securityeval) DATASET="$ROOT/benchmarks/securityeval_full.jsonl" ;;
    repobench)  DATASET="$ROOT/benchmarks/repobench_full.jsonl" ;;
    all)        DATASET="$ROOT/benchmarks/combined_research_30.jsonl" ;;
    *)
        echo "Invalid suite: $SUITE"
        exit 2
        ;;
esac

for FILE in "$PYTHON" "$RUFF" "$MYPY" "$BENCHMARK" "$CLI" "$DATASET"; do
    if [[ ! -e "$FILE" ]]; then
        echo "Missing required file: $FILE"
        exit 2
    fi
done

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
OUTPUT="$ROOT/benchmarks/runs/${RUN_ID}_${SUITE}"

mkdir -p "$OUTPUT"

exec > >(tee "$OUTPUT/run.log") 2>&1

echo "=================================================="
echo " HYDRAMEDA EMPIRICAL BENCHMARK"
echo "=================================================="
echo "Repository: $ROOT"
echo "Suite:      $SUITE"
echo "Run ID:     $RUN_ID"
echo "Output:     $OUTPUT"
echo

export HYDRAMEDA_ROOT="$ROOT"
export OBSIDIAN_VAULT_PATH="${OBSIDIAN_VAULT_PATH:-$HOME/ObsidianVault}"

cd "$ROOT"

echo "[1/6] Recording environment..."

git rev-parse HEAD | tee "$OUTPUT/git_commit.txt"
git status --short | tee "$OUTPUT/git_status.txt"

"$PYTHON" --version
"$PYTHON" -c "import platform; print(platform.platform())"

echo
echo "[2/6] Checking benchmark task collisions..."

# The existing benchmark harness removes matching task worktrees.
# Abort rather than risk deleting historical benchmark evidence.

"$PYTHON" - "$DATASET" "$ROOT" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

dataset = Path(sys.argv[1])
root = Path(sys.argv[2])

items = [
    json.loads(line)
    for line in dataset.read_text(encoding="utf-8").splitlines()
    if line.strip()
]

collisions = []

for item in items:
    task_id = item["task_id"]
    worktree = root / "worktrees" / task_id
    branch = f"hydrameda/{task_id}"

    result = subprocess.run(
        ["git", "-C", str(root), "branch", "--list", branch],
        capture_output=True,
        text=True,
        check=False,
    )

    if worktree.exists() or result.stdout.strip():
        collisions.append(task_id)

if collisions:
    print("ERROR: Existing benchmark task worktrees/branches detected:")
    for task_id in collisions:
        print(f"  - {task_id}")

    print(
        "\nPreserve these worktrees and branches. "
        "Do not run this benchmark until you have selected a safe "
        "isolated benchmark repository."
    )
    sys.exit(2)

print(f"Preflight passed: {len(items)} task IDs checked.")
PY

echo
echo "[3/6] Running specification fidelity regression tests..."

"$PYTHON" -m pytest -v tests/test_specification_fidelity.py \
    2>&1 | tee "$OUTPUT/fidelity_tests.log"

echo
echo "[4/6] Running complete test suite..."

"$PYTHON" -m pytest -q \
    2>&1 | tee "$OUTPUT/pytest.log"

echo
echo "[5/6] Running static quality checks..."

"$RUFF" check . \
    2>&1 | tee "$OUTPUT/ruff.log"

"$MYPY" . \
    2>&1 | tee "$OUTPUT/mypy.log"

echo
echo "[6/6] Starting empirical benchmark..."

"$PYTHON" "$BENCHMARK" \
    --suite "$SUITE" \
    --limit 0 \
    --cooldown "$COOLDOWN" \
    --repo-path "$ROOT" \
    --bin-path "$CLI" \
    --results-path "$OUTPUT/results.json" \
    --report-md "$OUTPUT/report.md" \
    --archive-dir "$OUTPUT/archive"

echo
echo "=================================================="
echo " BENCHMARK EXECUTION FINISHED"
echo "=================================================="

echo "Results: $OUTPUT/results.json"
echo "Report:  $OUTPUT/report.md"
echo "Logs:    $OUTPUT/run.log"

echo
echo "Extracted summary:"

"$PYTHON" - "$OUTPUT/results.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)

s = data["summary"]

print("Total tasks:", s["total"])
print("Initial passes:", s["initial_pass"], "/", s["total"])
print("Self-healed completions:", s["self_healed_completion"], "/", s["total"])
print("Initial pass rate:", s["initial_pass_rate"], "%")
print("Self-healed completion rate:", s["self_healed_completion_rate"], "%")
print("Net self-healing gain:", s["net_neuro_symbolic_gain_pct"], "%")
print("Execution failures:", s["execution_failures"])
print("Task failures:", s["task_failures"])
print("Average latency:", s["avg_latency_sec"], "seconds")
PY
