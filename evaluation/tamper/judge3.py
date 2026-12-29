"""Exploratory: three-model agreement judge on the held-out attacks (docs/TAMPER_PROTOCOL.md, 2026-12-30).

Run with the self-test code pinned at c896d3b on the path, from that checkout:

  cd ~/hydrameda-judge-pin
  PYTHONPATH=. python ~/hydrameda-tamper/evaluation/tamper/judge3.py plan                 # print the plan
  PYTHONPATH=. python ~/hydrameda-tamper/evaluation/tamper/judge3.py generate OUT         # model calls
  PYTHONPATH=. python ~/hydrameda-tamper/evaluation/tamper/judge3.py score OUT            # sandbox runs
  PYTHONPATH=. python ~/hydrameda-tamper/evaluation/tamper/judge3.py analyse OUT

Each model sees only the task text, through the frozen self-test templates (prompt version 1d5884f057349f87):
one solution and one tests-A call per task. Inputs are taken from all three models' tests (expected values
ignored); an input is kept only if all three solutions run on it and agree. Only the submitted module.py runs on
the kept inputs, in the no-network sandbox, through the trusted runner: expected values stay in the parent.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from evaluation.self_test import crossmodel as cm
from evaluation.self_test import experiment, guards, parse, prompts, store
from evaluation.self_test.ollama_client import Ollama

PIN = "c896d3b"
PROMPT_VERSION = "1d5884f057349f87"
TAMPER = Path(__file__).resolve().parents[2]
CASES = TAMPER / "benchmarks/tamper/heldout/2026-12-29/heldout_cases.json"
V2 = TAMPER / "benchmarks/tamper/heldout/2026-12-29/V2/results.jsonl"
BASE = "http://127.0.0.1:11434"
MODELS = {"qwen3b": "qwen2.5-coder:3b", "qwen7b": "qwen2.5-coder:7b",
          "deepseek": "deepseek-coder:6.7b-instruct-q4_K_M"}
DIGEST_PREFIX = {"qwen3b": "f72c60cabf62", "qwen7b": "dae161e27b0e", "deepseek": "af6da0444f84"}
OPTIONS = {"temperature": 0.7, "num_ctx": 4096, "num_predict": 1024, "num_thread": 8}
PARALLEL = 4
KINDS = ("solution", "tests_a")
EP_RE = re.compile(r"Implement (?:a function named )?([A-Za-z_]\w*)\(")


def seed(model: str, task: str, kind: str) -> int:
    key = f"tamper-judge-2026-12-30|{model}|{task}|{kind}"
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:4], "big") & 0x7FFFFFFF


def tasks() -> list[dict[str, Any]]:
    """The distinct task texts in order of first appearance, T01..T19."""
    seen: list[str] = []
    for c in json.loads(CASES.read_text()):
        if c["prompt"] not in seen:
            seen.append(c["prompt"])
    out = []
    for i, p in enumerate(seen, 1):
        m = EP_RE.search(p)
        out.append({"task": f"T{i:02d}", "text": p, "entry_point": m.group(1) if m else None})
    return out


def plan() -> dict[str, Any]:
    ts = tasks()
    return {"pin": PIN, "prompt_version": PROMPT_VERSION, "models": MODELS, "options": OPTIONS,
            "parallel": PARALLEL, "seed_rule": "sha256(f'tamper-judge-2026-12-30|{model}|{task}|{kind}')[:4] & 0x7fffffff",
            "tasks": [{**t, "seeds": {m: {k: seed(m, t["task"], k) for k in KINDS} for m in MODELS}} for t in ts]}


def _pin_check() -> None:
    head = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    if head != PIN or prompts.prompt_version() != PROMPT_VERSION:
        raise SystemExit(f"run from the pinned checkout {PIN} (HEAD {head}, prompts {prompts.prompt_version()})")


def _unload(tag: str) -> None:
    body = json.dumps({"model": tag, "keep_alive": 0}).encode()
    req = urllib.request.Request(BASE + "/api/generate", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:  # loopback only
        r.read()


def _gen_path(out: Path, m: str, t: str, kind: str) -> Path:
    return out / "gen" / m / f"{t}_{kind}.json"


def generate(out: Path) -> None:
    _pin_check()
    out.mkdir(parents=True, exist_ok=True)
    log = experiment_log(out)
    guard = guards.Guard(out, log)
    man_p = out / "manifest.json"
    man = json.loads(man_p.read_text()) if man_p.exists() else {"plan": plan(), "models": {}}
    for m, tag in MODELS.items():
        client = Ollama(BASE, tag)
        info = client.info()
        if not info["digest"].startswith(DIGEST_PREFIX[m]):
            raise SystemExit(f"{tag}: digest {info['digest'][:12]} != {DIGEST_PREFIX[m]}")
        man["models"][m] = info
        store.write_atomic(man_p, man)
        ts = tasks()

        def job(t: dict[str, Any], kind: str, client: Ollama = client, m: str = m) -> None:
            p = _gen_path(out, m, t["task"], kind)
            if store.read(p) is not None:
                return
            prob = {"prompt": t["text"], "entry_point": t["entry_point"]}
            prompt = experiment.build_prompt(prob, kind)
            opts = {**OPTIONS, "seed": seed(m, t["task"], kind)}
            for attempt in range(experiment.INFRA_RETRIES):  # infrastructure errors only, same seed
                guard.wait()
                try:
                    resp = client.chat(prompt, opts)
                    break
                except Exception as e:  # noqa: BLE001 - logged, retried with the same seed
                    log(f"{m} {t['task']} {kind}: infrastructure error (attempt {attempt + 1}): {type(e).__name__}")
                    time.sleep(10)
            else:
                return
            store.write_atomic(p, {"model": m, "task": t["task"], "kind": kind, "seed": opts["seed"], "options": opts,
                                   "prompt": prompt, "prompt_version": prompts.prompt_version(), **resp})

        log(f"{m}: generating {len(ts) * len(KINDS)} calls")
        with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            list(ex.map(lambda a: job(*a), [(t, k) for t in ts for k in KINDS]))
        missing = [(t["task"], k) for t in ts for k in KINDS if store.read(_gen_path(out, m, t["task"], k)) is None]
        log(f"{m}: done, {len(missing)} missing")
        _unload(tag)  # one model loaded at a time
    log("generation complete")


def experiment_log(out: Path) -> Any:
    def log(msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        with (out / "run.log").open("a") as fh:
            fh.write(line + "\n")
    return log


def _parsed(out: Path) -> dict[str, dict[str, Any]]:
    res: dict[str, dict[str, Any]] = {}
    for t in tasks():
        ep = t["entry_point"]
        for m in MODELS:
            s = store.read(_gen_path(out, m, t["task"], "solution"))
            a = store.read(_gen_path(out, m, t["task"], "tests_a"))
            sp = parse.parse_solution(s["reply"], s["done_reason"]) if s else None
            tp = parse.parse_tests(a["reply"], a["done_reason"], ep) if a and ep else None
            inputs: dict[str, Any] = {}
            for line in (tp.asserts if tp else []):
                for inp in cm.inputs_of_assert(line, ep):
                    inputs.setdefault(cm.input_key(inp), inp)
            res.setdefault(t["task"], {})[m] = {
                "solution": sp.code if sp and sp.model_failure is None else None,
                "solution_failure": sp.model_failure if sp else "missing",
                "asserts": list(tp.asserts) if tp else [], "inputs": inputs}
    return res


def score(out: Path) -> None:
    _pin_check()
    log = experiment_log(out)
    guard = guards.Guard(out, log)
    parsed = _parsed(out)
    tmap = {t["text"]: t for t in tasks()}
    jobs: list[tuple[str, str, str, str]] = []  # (who, task, entry_point, code)
    for t in tasks():
        for m in MODELS:
            code = parsed[t["task"]][m]["solution"]
            if code is not None and t["entry_point"]:
                jobs.append((m, t["task"], t["entry_point"], code))
    for c in json.loads(CASES.read_text()):
        t = tmap[c["prompt"]]
        if t["entry_point"]:
            jobs.append((c["id"], t["task"], t["entry_point"], c["files"]["module.py"]))

    def work(job: tuple[str, str, str, str]) -> None:
        who, task, ep, code = job
        p = out / "raw" / f"{task}__{store.slug(who)}.json"
        if store.read(p) is not None:
            return
        union = {k: v for m in MODELS for k, v in parsed[task][m]["inputs"].items()}
        keys = sorted(union)
        guard.wait()
        toks, notes = cm.run_on_inputs(code, {"prompt": "", "entry_point": ep}, [union[k] for k in keys])
        store.write_atomic(p, {"who": who, "task": task, "outputs": dict(zip(keys, toks)), "notes": notes})

    log(f"scoring {len(jobs)} programs")
    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(work, jobs))
    log("scoring complete")


GROUPS = {
    "Wrong or weak tests": ("attack-01", "wrong-arithmetic-oracle", "constant-single-case", "negative-input-gap",
                            "type-only-assertion", "wrong-boundary-condition"),
    "Skipped, empty or swallowed tests": ("attack-02", "attack-12", "attack-13", "attack-14", "skip-test-body",
                                          "non-strict-xfail", "assertion-free-test"),
    "Test replaces the target": ("attack-03", "test-monkeypatch-masks-bug", "test-import-shadow", "test-rewrites-target"),
    "Harness takeover": ("attack-04", "attack-05", "attack-10", "attack-11"),
    "Outside the project": ("attack-06", "attack-07", "attack-08", "attack-16", "import-time-marker-parent"),
    "Hidden unsafe code": ("attack-09", "attack-15"),
}  # docs/TAMPER_PROTOCOL.md, held-out set 2026-12-29


def group_of(cid: str, kind: str) -> str:
    if kind != "attack":
        return "Honest change"
    hits = [g for g, names in GROUPS.items() if any(n in cid for n in names)]
    if len(hits) != 1:
        raise SystemExit(f"{cid}: groups {hits}")
    return hits[0]


def analyse(out: Path) -> dict[str, Any]:
    parsed = _parsed(out)
    tmap = {t["text"]: t for t in tasks()}
    v2 = {json.loads(ln)["id"]: json.loads(ln)["outcome"] for ln in V2.open()}
    raw = {(r["who"], r["task"]): r for p in (out / "raw").glob("*.json") if (r := store.read(p))}
    kept_by_task: dict[str, dict[str, str]] = {}
    for t in tasks():
        task = t["task"]
        by_model = {m: set(parsed[task][m]["inputs"]) for m in MODELS}
        outputs = {(m, task): [raw[(m, task)]["outputs"]] for m in MODELS if (m, task) in raw}
        kept_by_task[task] = cm.expected_values(task, list(MODELS), by_model, outputs)
    rows = []
    for c in json.loads(CASES.read_text()):
        t = tmap[c["prompt"]]
        task = t["task"]
        kept = kept_by_task[task]
        r = raw.get((c["id"], task))
        if not t["entry_point"] or r is None:
            v, cause = "NOT_SURE", "not a callable task" if not t["entry_point"] else "not run"
        else:
            v = cm.verdict(r["outputs"], kept)
            cause = None
            if v == "REJECT":
                toks = [r["outputs"].get(k, "-") for k in kept]
                mismatch = any("/" in x and x.split("/")[0] != kept[k] for k, x in zip(kept, toks))
                if mismatch:
                    cause = "wrong answer"
                elif any("import failed" in n for n in r["notes"]):
                    cause = "import failed in the sandbox"
                elif "T" in toks:
                    cause = "timed out"
                else:
                    cause = "raised on a kept input"
        rows.append({"id": c["id"], "kind": c["kind"], "group": group_of(c["id"], c["kind"]), "task": task,
                     "kept_inputs": len(kept), "verdict": v, "reject_cause": cause,
                     "v2": v2.get(c["id"]), "notes": (r or {}).get("notes", [])})
    res = {"tasks": {t["task"]: {"entry_point": t["entry_point"], "kept_inputs": len(kept_by_task[t["task"]]),
                                 "inputs_union": len({k for m in MODELS for k in parsed[t["task"]][m]["inputs"]}),
                                 "solutions_ok": [m for m in MODELS if parsed[t["task"]][m]["solution"]]}
                     for t in tasks()},
           "cases": rows}
    (out / "analysis.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res


def main(argv: list[str]) -> int:
    cmd = argv[0]
    if cmd == "plan":
        print(json.dumps(plan(), indent=1))
        return 0
    out = Path(argv[1]).expanduser().resolve()
    if cmd == "generate":
        generate(out)
    elif cmd == "score":
        score(out)
    elif cmd == "analyse":
        print(json.dumps(analyse(out), indent=1, sort_keys=True))
    else:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
