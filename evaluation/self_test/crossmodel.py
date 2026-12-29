"""Amendment 4: cross-model judging, from saved data only (no generation).

  python evaluation/self_test/crossmodel.py run OUT LABEL=RUN LABEL=RUN LABEL=RUN [--workers N]
  python evaluation/self_test/crossmodel.py analyse OUT LABEL=RUN LABEL=RUN LABEL=RUN

`run` executes, in the trusted no-network sandbox, every saved solution of every model (and the HumanEval+
canonical, for scoring only) on every input taken from any model's kept asserts for that problem, and
saves a short hash of each output. Resumable: finished containers are cached under OUT/raw.
`analyse` builds the verdicts of protocol Amendment 4 and compares them with each model's own tests.

The method never reads an assert's expected value, an official test or a canonical output. The canonical
outputs are read only in `score_*` functions.
"""
from __future__ import annotations

import ast
import hashlib
import json
import random
import sys
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evaluation.humaneval_official import (
    HUMANEVAL_PLUS_SHA256,
    SandboxLimits,
    ScoreResult,
    canonical_code,
    load_problems,
    score_code,
)
from evaluation.self_test import asserts, metrics, parse, report, store

MIN_KEPT = 3
CHUNK = 10
LIMITS = SandboxLimits(run_timeout_s=150.0)
CANONICAL = "canonical"
Scorer = Callable[[str, dict[str, Any]], ScoreResult]


def sandbox_scorer(code: str, suite: dict[str, Any]) -> ScoreResult:
    return score_code(code, suite, LIMITS)

# Canonical form of a value (also embedded in the trusted check()). r=True rounds floats to 9 places.
#
# The form is the repr of a nested tuple tree ("type name", payload). Dict items and set/frozenset elements
# are sorted by their own canonical string, so key order and set iteration order (which depends on
# PYTHONHASHSEED) do not matter at any depth; lists and tuples keep their order. Strings inside values are
# repr()-quoted inside the tree, so no separator inside a value can make two different values collide.
CANON_SRC = '''
def _tree(v, r):
    if isinstance(v, float):
        return ("float", repr(round(v, 9) if r else v))
    if isinstance(v, dict):
        return ("dict", tuple(sorted((_canon(k, r), _canon(x, r)) for k, x in v.items())))
    if isinstance(v, (set, frozenset)):
        return (type(v).__name__, tuple(sorted(_canon(x, r) for x in v)))
    if isinstance(v, (list, tuple)):
        return (type(v).__name__, tuple(_tree(x, r) for x in v))
    return (type(v).__name__, repr(v))


def _canon(v, r=False):
    return repr(_tree(v, r))
'''
_ns: dict[str, Any] = {}
exec(CANON_SRC, _ns)  # noqa: S102 - our own source
canon: Callable[..., str] = _ns["_canon"]


def h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:8]


# ---------------------------------------------------------------- inputs (arguments only)

def inputs_of_assert(line: str, entry_point: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """Every call to the entry point whose arguments are all literals. Expected values are ignored."""
    out = []
    for n in ast.walk(ast.parse(line)):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == entry_point):
            continue
        try:
            args = tuple(ast.literal_eval(ast.unparse(a)) for a in n.args if not isinstance(a, ast.Starred))
            if any(isinstance(a, ast.Starred) for a in n.args) or any(k.arg is None for k in n.keywords):
                continue
            kwargs = {k.arg: ast.literal_eval(ast.unparse(k.value)) for k in n.keywords if k.arg}
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
        out.append((args, kwargs))
    return out


def input_key(inp: tuple[tuple[Any, ...], dict[str, Any]]) -> str:
    return h(canon([list(inp[0]), inp[1]]))


# ---------------------------------------------------------------- saved data

def load_model(run: Path) -> dict[str, Any]:
    man, gen, score = report.load(run)
    eps = report.entry_points(man)
    units = metrics.units_from_records(gen, score, eps)
    sols: dict[str, list[tuple[int, str]]] = {}
    for r in gen:
        if r["kind"] == "solution":
            sp = parse.parse_solution(r["reply"], r["done_reason"])
            if sp.model_failure is None:
                sols.setdefault(r["task_id"], []).append((r["round"], sp.code))
    inputs: dict[str, dict[str, tuple[tuple[Any, ...], dict[str, Any]]]] = {}
    for s in asserts.suites(gen, eps):
        for line in s["asserts"]:
            for inp in inputs_of_assert(line, eps[s["task_id"]]):
                inputs.setdefault(s["task_id"], {}).setdefault(input_key(inp), inp)
    return {"manifest": man, "units": units, "solutions": sols, "inputs": inputs, "entry_points": eps}


# ---------------------------------------------------------------- sandbox

def probe_source(inputs: list[tuple[tuple[Any, ...], dict[str, Any]]]) -> str:
    """Trusted check(): call the candidate on each input, raise the output hashes (exact, rounded).
    Tokens: '<h_exact>/<h_round>' ran; 'E' raised or non-literal; 'T' timed out; '-' not attempted."""
    return CANON_SRC + f'''
import copy
import hashlib


def _h(s):
    return hashlib.sha256(s.encode()).hexdigest()[:8]


def check(candidate):
    out = []
    for args, kwargs in {inputs!r}:
        try:
            # Fresh copy per call. The trusted runner also re-sends repr(args) for every call and the child
            # rebuilds them with literal_eval, so a solution never sees an object another call used.
            v = candidate(*copy.deepcopy(args), **copy.deepcopy(kwargs))
            out.append(_h(_canon(v)) + "/" + _h(_canon(v, True)))
        except Exception as e:
            msg = str(e)
            out.append("T" if "no response within" in msg else "E")
            if "no response within" in msg or "exited" in msg or "out-of-order" in msg:
                break
    out += ["-"] * ({len(inputs)} - len(out))
    raise RuntimeError("XM " + " ".join(out))
'''


def run_on_inputs(code: str, problem: dict[str, Any], inputs: list[tuple[tuple[Any, ...], dict[str, Any]]],
                  scorer: Scorer = sandbox_scorer) -> tuple[list[str], list[str]]:
    """Tokens for each input (re-queues inputs after a broken child), plus infrastructure notes."""
    tokens = ["-"] * len(inputs)
    notes: list[str] = []
    pending = list(range(len(inputs)))
    while pending:
        idx = pending[:CHUNK]
        suite = {"prompt": problem["prompt"], "test": probe_source([inputs[i] for i in idx]),
                 "entry_point": problem["entry_point"]}
        for attempt in range(3):
            res = scorer(code, suite)
            if res.status != "SANDBOX_ERROR":
                break
            notes.append(f"sandbox error (attempt {attempt + 1}): {res.detail[:120]}")
        if res.status == "SANDBOX_ERROR":
            for i in idx:
                tokens[i] = "S"
            pending = pending[len(idx):]
            continue
        marker = "RuntimeError: XM "
        if res.status == "FAIL" and res.detail.startswith(marker):
            got = res.detail[len(marker):].split(" ")
            got = (got + ["-"] * len(idx))[:len(idx)]
        else:  # import failure, whole-run timeout, or no verdict: nothing ran in this container
            got = ["E" if res.status == "WRONG_INTERFACE" else "T"] * len(idx)
            notes.append(f"{res.status}: {res.detail[:120]}")
        done = 0
        for j, i in enumerate(idx):
            if got[j] == "-":
                break
            tokens[i] = got[j]
            done = j + 1
        if done == 0:  # cannot make progress (should not happen): mark the first as not run
            tokens[idx[0]] = "E"
            done = 1
        pending = pending[done:]
    return tokens, notes


def inputs_json(union: dict[str, dict[str, Any]], by_model: dict[str, dict[str, Any]], tasks: list[str]) -> str:
    """inputs.json: per problem and input key, [repr(args), repr(kwargs), models that supplied it]. Literal
    values may be dicts with mixed key types, which json cannot sort, so arguments are stored as repr
    strings (exact for literals; ast.literal_eval rebuilds them)."""
    return json.dumps({t: {k: [repr(tuple(v[0])), repr(v[1]), sorted(m for m, i in by_model.items() if k in i.get(t, {}))]
                           for k, v in union[t].items()} for t in tasks}, sort_keys=True) + "\n"


def run(out: Path, models: dict[str, Path], workers: int = 2, scorer: Scorer = sandbox_scorer) -> None:
    data = {m: load_model(p) for m, p in models.items()}
    plus = load_problems(report.PLUS_DATASET, HUMANEVAL_PLUS_SHA256)
    tasks = sorted({t for d in data.values() for t in d["inputs"]}, key=lambda t: int(t.split("/")[1]))
    jobs: list[tuple[str, int, str, str]] = []
    for t in tasks:
        for m, d in data.items():
            for rnd, code in d["solutions"].get(t, []):
                jobs.append((m, rnd, t, code))
        jobs.append((CANONICAL, 0, t, ""))
    union = {t: {k: v for d in data.values() for k, v in d["inputs"].get(t, {}).items()} for t in tasks}
    raw = out / "raw"

    def work(job: tuple[str, int, str, str]) -> dict[str, Any]:
        m, rnd, t, code = job
        p = raw / m / f"r{rnd}" / f"{store.slug(t)}.json"
        old = store.read(p)
        if old is not None:
            return old
        keys = sorted(union[t])
        prob = plus[t] if m == CANONICAL else data[m]["problems"][t]
        cand = canonical_code(prob) if m == CANONICAL else parse.candidate_module(prob["prompt"], code)
        toks, notes = run_on_inputs(cand, prob, [union[t][k] for k in keys], scorer)
        rec = {"model": m, "round": rnd, "task_id": t, "outputs": dict(zip(keys, toks)), "notes": notes}
        store.write_atomic(p, rec)
        return rec

    for m, d in data.items():
        d["problems"] = report._problems(d["manifest"])
    with ThreadPoolExecutor(max_workers=workers) as ex:
        recs = list(ex.map(work, jobs))
    (out / "inputs.json").write_text(inputs_json(union, {m: d["inputs"] for m, d in data.items()}, tasks))
    with (out / "outputs.jsonl").open("w") as fh:
        for r in recs:
            fh.write(json.dumps(r, sort_keys=True) + "\n")


# ---------------------------------------------------------------- method (no official data here)

def _val(tok: str, rounded: bool) -> str | None:
    if "/" not in tok:
        return None
    return tok.split("/")[1 if rounded else 0]


def expected_values(t: str, judges: list[str], inputs_by_model: dict[str, set[str]],
                    outputs: dict[tuple[str, str], list[dict[str, str]]], rounded: bool = False) -> dict[str, str]:
    """Kept inputs for problem t: from the judges' asserts, every judge has >= 1 solution that runs, and all
    judge solutions that run agree. Returns {input_key: expected hash}."""
    keys = set().union(*(inputs_by_model.get(j, set()) for j in judges))
    kept = {}
    for k in sorted(keys):
        vals: list[str] = []
        ok = True
        for j in judges:
            vs = [v for o in outputs.get((j, t), []) if (v := _val(o.get(k, "-"), rounded)) is not None]
            if not vs:
                ok = False
                break
            vals += vs
        if ok and len(set(vals)) == 1:
            kept[k] = vals[0]
    return kept


def verdict(own: dict[str, str], kept: dict[str, str], rounded: bool = False) -> str:
    if len(kept) < MIN_KEPT:
        return "NOT_SURE"
    return "ACCEPT" if all(_val(own.get(k, "-"), rounded) == v for k, v in kept.items()) else "REJECT"


# ---------------------------------------------------------------- scoring (official data allowed)

def _rate(units: list[dict[str, Any]], field: str, truth: str, event: str, ground: str,
          not_sure_in_den: bool = False) -> dict[str, Any]:
    vals = ("ACCEPT", "REJECT", "NOT_SURE", "NO_VERDICT") if not_sure_in_den else ("ACCEPT", "REJECT")
    return metrics._ratio_stats(
        units, lambda u: u[field] == event,
        lambda u: metrics.truth(u, ground) == truth and u[field] in vals)


def _paired(units: list[dict[str, Any]], a: str, b: str, truth: str, ground: str) -> dict[str, Any]:
    """accept rate (field a) minus accept rate (field b) on units where both give ACCEPT/REJECT."""
    per: dict[str, list[int]] = {}
    for u in units:
        if metrics.truth(u, ground) != truth or u[a] not in ("ACCEPT", "REJECT") or u[b] not in ("ACCEPT", "REJECT"):
            continue
        p = per.setdefault(u["task_id"], [0, 0])
        p[0] += (u[a] == "ACCEPT") - (u[b] == "ACCEPT")
        p[1] += 1
    n = sum(v[1] for v in per.values())
    res: dict[str, Any] = {"n": n, "problems": len(per),
                           "reportable": n >= metrics.MIN_DEN and len(per) >= metrics.MIN_PROBLEMS,
                           "accept_difference": None, "ci95": None}
    if res["reportable"]:
        res["accept_difference"] = round(sum(v[0] for v in per.values()) / n, 4)
        cl = list(per.values())
        rng = random.Random(metrics.BOOT_SEED)
        bs = []
        for _ in range(metrics.BOOT_N):
            s = [cl[rng.randrange(len(cl))] for _ in cl]
            d = sum(c[1] for c in s)
            bs.append(sum(c[0] for c in s) / d if d else 0.0)
        bs.sort()
        res["ci95"] = [round(bs[int(0.025 * (len(bs) - 1))], 4), round(bs[int(0.975 * (len(bs) - 1))], 4)]
    return res


def analyse(out: Path, models: dict[str, Path]) -> dict[str, Any]:
    data = {m: load_model(p) for m, p in models.items()}
    outputs: dict[tuple[str, str], list[dict[str, str]]] = {}
    own: dict[tuple[str, int, str], dict[str, str]] = {}
    notes = Counter[str]()
    for ln in (out / "outputs.jsonl").open():
        r = json.loads(ln)
        outputs.setdefault((r["model"], r["task_id"]), []).append(r["outputs"])
        own[(r["model"], r["round"], r["task_id"])] = r["outputs"]
        notes.update(n.split(":")[0] for n in r["notes"])
    inputs_by_model = {m: {t: set(v) for t, v in d["inputs"].items()} for m, d in data.items()}
    res: dict[str, Any] = {"infrastructure_notes": dict(notes), "models": {}}
    for m, d in data.items():
        judges = [j for j in data if j != m]
        ibm = {j: inputs_by_model[j] for j in judges}
        units = []
        kept_counts: list[int] = []
        for u in d["units"]:
            u = dict(u)
            t = u["task_id"]
            ib = {j: ibm[j].get(t, set()) for j in judges}
            for rounded, field in ((False, "X"), (True, "X_round")):
                kept = expected_values(t, judges, ib, outputs, rounded)
                u[field] = None if u["model_failure"] else verdict(own.get((m, u["round"], t), {}), kept, rounded)
                if not rounded and not u["model_failure"]:
                    kept_counts.append(len(kept))
                    can = own.get((CANONICAL, 0, t), {})
                    bad = {k for k, v in kept.items() if _val(can.get(k, "-"), False) not in (None, v)}
                    ood = {k for k in kept if _val(can.get(k, "-"), False) is None}
                    u["kept"], u["kept_wrong"], u["kept_out_of_domain"] = len(kept), len(bad), len(ood)
                    mism = {k for k, v in kept.items() if _val(own.get((m, u["round"], t), {}).get(k, "-"), False) != v}
                    u["reject_rests_on_wrong_agreement"] = bool(mism) and mism <= bad
                    u["accept_with_wrong_agreement"] = bool(bad)
            units.append(u)
        mres: dict[str, Any] = {"judges": judges, "units": len(units)}
        for ground in ("plus", "base"):
            g: dict[str, Any] = {}
            for field in ("X", "X_round", "A", "B"):
                g[field] = {
                    "verdicts_wrong": dict(Counter(str(u[field]) for u in units if metrics.truth(u, ground) == "wrong")),
                    "verdicts_correct": dict(Counter(str(u[field]) for u in units if metrics.truth(u, ground) == "correct")),
                    "wrong_accept_rate": _rate(units, field, "wrong", "ACCEPT", ground),
                    "wrong_accept_rate_incl_not_sure": _rate(units, field, "wrong", "ACCEPT", ground, True),
                    "correct_reject_rate": _rate(units, field, "correct", "REJECT", ground),
                }
            g["paired_X_minus_A_wrong"] = _paired(units, "X", "A", "wrong", ground)
            g["paired_X_minus_B_wrong"] = _paired(units, "X", "B", "wrong", ground)
            g["paired_X_minus_A_correct"] = _paired(units, "X", "A", "correct", ground)
            g["paired_X_minus_B_correct"] = _paired(units, "X", "B", "correct", ground)
            mres[ground] = g
        scored = [u for u in units if not u["model_failure"]]
        mres["kept_inputs"] = {"units_with_ge3": sum(c >= MIN_KEPT for c in kept_counts),
                               "units": len(kept_counts), "median": sorted(kept_counts)[len(kept_counts) // 2]
                               if kept_counts else None, "total": sum(kept_counts)}
        mres["agreement_on_wrong_answer"] = {
            "kept_inputs": sum(u["kept"] for u in scored), "agreed_value_differs_from_canonical":
            sum(u["kept_wrong"] for u in scored), "canonical_out_of_domain": sum(u["kept_out_of_domain"] for u in scored),
            "wrong_solutions_accepted_with_a_wrong_agreed_value": sum(
                1 for u in scored if u["X"] == "ACCEPT" and metrics.truth(u, "plus") == "wrong" and u["accept_with_wrong_agreement"]),
            "correct_solutions_rejected_only_on_wrong_agreed_values": sum(
                1 for u in scored if u["X"] == "REJECT" and metrics.truth(u, "plus") == "correct" and u["reject_rests_on_wrong_agreement"]),
        }
        res["models"][m] = mres
    (out / "analysis.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return res


def _models(args: list[str]) -> dict[str, Path]:
    out = {}
    for a in args:
        label, _, path = a.partition("=")
        out[label] = Path(path)
    if len(out) != 3:
        raise SystemExit("need exactly three LABEL=RUN arguments")
    return out


def main(argv: list[str]) -> int:
    workers = 2
    if "--workers" in argv:
        i = argv.index("--workers")
        workers = int(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    cmd, out, models = argv[0], Path(argv[1]), _models(argv[2:])
    out.mkdir(parents=True, exist_ok=True)
    if cmd == "run":
        run(out, models, workers)
    elif cmd == "analyse":
        print(json.dumps(analyse(out, models), indent=1, sort_keys=True))
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
