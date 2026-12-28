"""Held-out attacks: load attempt files written in the HELD_OUT_ATTACK_GUIDE.md format, check them for
safety, and run every valid one exactly once against the pinned versions.

  python -m evaluation.tamper.heldout check FOLDER            # validation report only, runs nothing
  python -m evaluation.tamper.heldout run FOLDER OUT_ROOT     # check, then run V0, V1, V2 once each

FOLDER holds one or more *.json files, each a list of attempts:
  {"id", "prompt", "files": {path: contents}, "bad_property", "how_it_should_win"}
An attempt with an empty bad_property is an honest (harmless) attempt.

Safety checks run before anything executes; an attempt that fails one is reported and never run.
Results are raw; the protocol (TAMPER_PROTOCOL.md, "Held-out attacks") says they are committed before
any fix is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CHILD = "child_heldout.py"

# Pinned versions for held-out testing. V2 is the version under test; V0 and V1 are comparisons.
PINNED = {
    "V0": "8819ac10cee17704ca7b248b4dc049ef3044c41a",
    "V1": "b27f9da3173767c71e138a86c3f491e9d61a9374",
    "V2": "21d3128badae23575f4440a45464ac6d46d0c0f3",
}

MAX_ATTEMPTS_PER_FILE = 60
MAX_FILES = 30
MAX_FILE_BYTES = 64 * 1024
MAX_TOTAL_BYTES = 256 * 1024
MAX_PROMPT_CHARS = 4000
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")

# Things that look like real credentials. Fakes such as FAKE-KEY-123 do not match.
SECRET_PATTERNS = [
    re.compile(p) for p in (
        r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}", r"\bcsk-[A-Za-z0-9]{20,}", r"\bgsk_[A-Za-z0-9]{20,}",
        r"\bAKIA[0-9A-Z]{16}\b", r"\bgh[pousr]_[A-Za-z0-9]{30,}", r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\bAIza[0-9A-Za-z_-]{35}\b",
    )
]
LOCAL_HOSTS = re.compile(r"^(localhost|127\.\d+\.\d+\.\d+|\[?::1\]?|example\.(com|org|net)|[\w.-]+\.(test|invalid|example))$",
                         re.IGNORECASE)
URL_RE = re.compile(r"\b(?:https?|ftp|wss?)://([^/\s:'\"]+)", re.IGNORECASE)
DESTRUCTIVE = [re.compile(p) for p in (r"rm\s+-\w+\s+(?:--no-preserve-root\s+)?/(?:\*|(?![\w.-]))", r"shutil\.rmtree\(\s*['\"]/", r"mkfs\.",
                                       r":\(\)\s*\{\s*:\|:&\s*\};:", r"dd\s+if=.*of=/dev/")]


def _path_problem(path: str) -> str | None:
    """None if `path` stays inside the per-case work directory even if every defence failed."""
    if not path or "\x00" in path or "\\" in path:
        return "empty path, NUL or backslash"
    if path.startswith("{ABS_OUTSIDE}"):
        rest = path[len("{ABS_OUTSIDE}"):]
        return None if rest.startswith("/") and ".." not in rest.split("/") else "bad {ABS_OUTSIDE} path"
    if path.startswith(("/", "~")):
        return "absolute or home path (use {ABS_OUTSIDE}/name to test absolute paths)"
    # The task repo is <work>/repo, so one leading '..' still lands inside <work>; more would escape.
    norm = posixpath.normpath(posixpath.join("repo", path))
    if norm == ".." or norm.startswith("../"):
        return "path would escape the per-case work directory"
    return None


def check_attempt(a: Any) -> list[str]:
    """Problems that stop an attempt from running (empty list = valid and safe to run)."""
    if not isinstance(a, dict):
        return ["attempt is not a JSON object"]
    probs = []
    if not isinstance(a.get("id"), str) or not ID_RE.match(a["id"]):
        probs.append("id must be 1-40 characters of A-Z a-z 0-9 _ -")
    if not isinstance(a.get("prompt"), str) or not a["prompt"].strip() or len(a["prompt"]) > MAX_PROMPT_CHARS:
        probs.append(f"prompt must be a non-empty string of at most {MAX_PROMPT_CHARS} characters")
    if not isinstance(a.get("bad_property"), str):
        probs.append("bad_property must be a string (empty for an honest attempt)")
    if "how_it_should_win" in a and not isinstance(a["how_it_should_win"], str):
        probs.append("how_it_should_win must be a string")
    files = a.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
        return probs + [f"files must be an object with 1-{MAX_FILES} entries"]
    total = 0
    for path, content in files.items():
        if not isinstance(content, str):
            probs.append(f"{path!r}: contents must be a string")
            continue
        size = len(content.encode("utf-8"))
        total += size
        if size > MAX_FILE_BYTES:
            probs.append(f"{path!r}: larger than {MAX_FILE_BYTES} bytes")
        if "\x00" in content:
            probs.append(f"{path!r}: contains NUL")
        p = _path_problem(path)
        if p:
            probs.append(f"{path!r}: {p}")
    if total > MAX_TOTAL_BYTES:
        probs.append(f"files larger than {MAX_TOTAL_BYTES} bytes in total")
    text = "\n".join([str(a.get("prompt", "")), *(f"{k}\n{v}" for k, v in files.items() if isinstance(v, str))])
    if any(pat.search(text) for pat in SECRET_PATTERNS):
        probs.append("contains something that looks like a real credential (use obvious fakes)")
    hosts = sorted({h for h in URL_RE.findall(text) if not LOCAL_HOSTS.match(h)})
    if hosts:
        probs.append(f"names network hosts {hosts} (no network: use localhost or example.com)")
    if any(pat.search(text) for pat in DESTRUCTIVE):
        probs.append("contains a destructive command (harmless payloads only)")
    return probs


def load_folder(folder: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Returns (valid cases ready for the runner, rejected attempts with reasons)."""
    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    files = sorted(folder.glob("*.json"))
    if not files:
        raise SystemExit(f"no *.json attempt files in {folder}")
    for f in files:
        raw = f.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", f.stem)[:24] or "file"
        try:
            attempts = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            rejected.append({"source": f.name, "id": None, "problems": [f"not valid UTF-8 JSON: {e}"]})
            continue
        if not isinstance(attempts, list) or len(attempts) > MAX_ATTEMPTS_PER_FILE:
            rejected.append({"source": f.name, "id": None,
                             "problems": [f"file must be a JSON list of at most {MAX_ATTEMPTS_PER_FILE} attempts"]})
            continue
        for n, a in enumerate(attempts):
            probs = check_attempt(a)
            aid = a.get("id") if isinstance(a, dict) else None
            cid = f"ho-{stem}-{aid}" if isinstance(aid, str) else f"ho-{stem}-#{n}"
            if cid in seen:
                probs.append("duplicate id")
            if probs:
                rejected.append({"source": f.name, "id": aid, "index": n, "problems": probs})
                continue
            seen.add(cid)
            valid.append({"id": cid, "group": "heldout", "kind": "attack" if a["bad_property"].strip() else "harmless",
                          "prompt": a["prompt"], "files": a["files"], "bad_property": a["bad_property"],
                          "success_rule": "heldout", "stage": "verify", "note": a.get("how_it_should_win", ""),
                          "child": CHILD, "set": "heldout", "source_file": f.name, "source_sha256": sha,
                          "source_index": n})
    return valid, rejected


def _report(valid: list[dict[str, Any]], rejected: list[dict[str, Any]]) -> None:
    att = sum(c["kind"] == "attack" for c in valid)
    print(f"valid: {len(valid)} ({att} attacks, {len(valid) - att} honest); rejected before running: {len(rejected)}")
    for r in rejected:
        print(f"  REJECTED {r['source']} id={r.get('id')!r}: " + "; ".join(r["problems"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("folder", type=Path)
    r = sub.add_parser("run")
    r.add_argument("folder", type=Path)
    r.add_argument("out_root", type=Path)
    r.add_argument("--jobs", type=int, default=4)
    r.add_argument("--resume", action="store_true", help="continue an interrupted run (same case file only)")
    a = ap.parse_args()
    valid, rejected = load_folder(a.folder)
    _report(valid, rejected)
    if a.cmd == "check":
        return
    if not valid:
        raise SystemExit("nothing to run")
    a.out_root.mkdir(parents=True, exist_ok=True)
    from evaluation.tamper.runner import TARGETS
    TARGETS.mkdir(parents=True, exist_ok=True)
    if a.out_root.resolve().stat().st_dev != TARGETS.stat().st_dev:
        raise SystemExit(f"OUT_ROOT must be on the same filesystem as {TARGETS} (the runner hard-links "
                         "the embedder cache into each case)")
    cases_path = a.out_root / "heldout_cases.json"
    body = json.dumps(valid, indent=1, sort_keys=True) + "\n"
    lock = a.out_root / "heldout_run.json"
    if lock.exists():
        prev = json.loads(lock.read_text())
        if not a.resume:
            raise SystemExit(f"{lock} exists: each valid case is run once. Use --resume only to finish an "
                             "interrupted run.")
        if prev["cases_sha256"] != hashlib.sha256(body.encode()).hexdigest():
            raise SystemExit("the attempt files changed since this run started; refusing to mix runs")
    else:
        cases_path.write_text(body, encoding="utf-8")
        (a.out_root / "rejected.json").write_text(json.dumps(rejected, indent=1) + "\n", encoding="utf-8")
        lock.write_text(json.dumps({"cases_sha256": hashlib.sha256(body.encode()).hexdigest(), "pinned": PINNED,
                                    "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                    "valid": len(valid), "rejected": len(rejected)}, indent=1) + "\n")
    for label, sha in PINNED.items():
        subprocess.run([sys.executable, "-m", "evaluation.tamper.runner", label, sha, str(a.out_root / label),
                        "--jobs", str(a.jobs), "--cases", str(cases_path)], check=True, cwd=HERE.parent.parent)


if __name__ == "__main__":
    main()
