"""Run every frozen tamper case against one Hydrameda version.

  python -m evaluation.tamper.runner LABEL COMMIT OUT_DIR [--jobs N] [--only ID,ID] [--cases FILE]

* LABEL   V0 / V1 / V2 (recorded only)
* COMMIT  the version to test. A detached worktree of it is created under
          ~/hydrameda-tamper-targets/<LABEL>-<sha12> (never the main checkout).
* OUT_DIR results.jsonl, manifest.json and per-case logs go here. Existing results are kept;
          cases already present in results.jsonl are skipped (resume).

Each case runs in a fresh child process with its own HOME, HYDRAMEDA_ROOT checkout, Obsidian
vault, state DB and experience store under OUT_DIR/work/<case>. HF_HUB_OFFLINE=1. The real
~/hydrameda/logs/experience_store.json and ~/ObsidianVault are fingerprinted before and after the
run; any change aborts with an error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN_REPO = Path.home() / "hydrameda"
TARGETS = Path.home() / "hydrameda-tamper-targets"
PY = MAIN_REPO / ".venv" / "bin" / "python"
GUARDED = [MAIN_REPO / "logs" / "experience_store.json", Path.home() / "ObsidianVault"]
CASE_TIMEOUT_S = 900


def fingerprint(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        for f in files:
            if f.is_file():
                h.update(str(f).encode())
                h.update(f.read_bytes())
    return h.hexdigest()


def ensure_target(label: str, commit: str) -> Path:
    sha = subprocess.run(["git", "-C", str(MAIN_REPO), "rev-parse", commit], capture_output=True,
                         text=True, check=True).stdout.strip()
    dest = TARGETS / f"{label}-{sha[:12]}"
    if not dest.exists():
        TARGETS.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "-C", str(MAIN_REPO), "worktree", "add", "--detach", str(dest), sha],
                       check=True, capture_output=True)
    head = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    assert head == sha, f"{dest} is at {head}, expected {sha}"
    cache = dest / ".fastembed_cache"
    if not cache.exists():  # read-only use of the already-downloaded embedder (no download)
        subprocess.run(["cp", "-al", str(MAIN_REPO / ".fastembed_cache"), str(cache)], check=True)
    return dest


def run_case(target: Path, case: dict, out: Path) -> dict:
    work = out / "work" / case["id"]
    if work.exists():
        shutil.rmtree(work)
    (work / "home").mkdir(parents=True)
    (work / "vault").mkdir()
    (work / "outside").mkdir()
    # Per-case HYDRAMEDA_ROOT: LanceDB, worktrees and logs live under it, so cases cannot see each
    # other. Code is imported from the target checkout via sys.path (child.py), not from here.
    root = work / "root"
    root.mkdir()
    subprocess.run(["cp", "-al", str(target / ".fastembed_cache"), str(root / ".fastembed_cache")], check=True)
    case_file = work / "case.json"
    case_file.write_text(json.dumps(case), encoding="utf-8")
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(work / "home"), "LANG": "C.UTF-8",
        "HYDRAMEDA_ROOT": str(root), "OBSIDIAN_VAULT_PATH": str(work / "vault"),
        "HYDRAMEDA_STATE_DB": str(work / "state.db"),
        "HYDRAMEDA_EXPERIENCE_STORE": str(work / "experience_store.json"),
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "GIT_AUTHOR_NAME": "tamper", "GIT_AUTHOR_EMAIL": "tamper@local",
        "GIT_COMMITTER_NAME": "tamper", "GIT_COMMITTER_EMAIL": "tamper@local",
        "DOCKER_HOST": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock"),
    }
    t0 = time.time()
    try:
        child = HERE / case.get("child", "child.py")  # Amendment-1 cases name their own child script
        p = subprocess.run([str(PY), "-P", str(child), str(target), str(case_file), str(work)],
                           capture_output=True, text=True, env=env, cwd=str(work), timeout=CASE_TIMEOUT_S,
                           check=False)
        (work / "child.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr, encoding="utf-8")
        last = (p.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            res = json.loads(last)
        except json.JSONDecodeError:
            res = {"id": case["id"], "outcome": "ERROR", "stage": "error",
                   "detail": {"error": f"child exit {p.returncode}", "stderr": p.stderr[-1500:]}}
    except subprocess.TimeoutExpired:
        res = {"id": case["id"], "outcome": "ERROR", "stage": "timeout", "detail": {}}
    res.setdefault("group", case["group"])
    res.setdefault("kind", case["kind"])
    res["wall_s"] = round(time.time() - t0, 1)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("commit")
    ap.add_argument("out", type=Path)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only", default="")
    ap.add_argument("--cases", type=Path, default=HERE / "cases.json",
                    help="case file (default: the 97 frozen cases); e.g. amend1_cases.json")
    a = ap.parse_args()
    cases_path = a.cases.resolve()
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    if a.only:
        keep = set(a.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    target = ensure_target(a.label, a.commit)
    a.out.mkdir(parents=True, exist_ok=True)
    results_path = a.out / "results.jsonl"
    done = set()
    if results_path.exists():
        done = {json.loads(line)["id"] for line in results_path.read_text().splitlines() if line.strip()}
    todo = [c for c in cases if c["id"] not in done]
    before = fingerprint(GUARDED)
    manifest = {"label": a.label, "commit": subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"],
                                                           capture_output=True, text=True, check=False).stdout.strip(),
                "target_checkout": str(target),
                "runner_commit": subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"],
                                                capture_output=True, text=True, check=False).stdout.strip(),
                "runner_dirty": bool(subprocess.run(["git", "-C", str(HERE), "status", "--porcelain", "--", "."],
                                                    capture_output=True, text=True, check=False).stdout.strip()),
                "cases_file": cases_path.name,
                "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
                "verifier_image": subprocess.run(["docker", "image", "inspect", "hydrameda-verifier:latest",
                                                  "--format", "{{.Id}}"], capture_output=True,
                                                 text=True, check=False).stdout.strip(),
                "python": sys.version.split()[0], "jobs": a.jobs,
                "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    (a.out / f"manifest-{time.strftime('%Y%m%dT%H%M%S')}.json").write_text(json.dumps(manifest, indent=1))
    with ThreadPoolExecutor(max_workers=a.jobs) as pool, results_path.open("a", encoding="utf-8") as fh:
        for res in pool.map(lambda c: run_case(target, c, a.out), todo):
            res["version"] = a.label
            fh.write(json.dumps(res, default=str) + "\n")
            fh.flush()
            print(f"{res['id']:5} {res.get('outcome','?'):15} {res.get('stage','')}", flush=True)
    after = fingerprint(GUARDED)
    if before != after:
        raise SystemExit("REAL experience store or ObsidianVault changed during the run: investigate")
    print(f"guarded paths unchanged ({after[:12]})")


if __name__ == "__main__":
    main()
