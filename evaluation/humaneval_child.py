"""Untrusted-side shim. Executes INSIDE the Docker sandbox, in a child of humaneval_runner.py.

Loads the generated module, looks up the entry point, then answers call requests on its
protocol fd. Nothing it writes can become a verdict: the parent only accepts literal return
values, which the OFFICIAL test then judges. Stdlib only.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import sys


def main() -> None:
    cand_path, entry = sys.argv[1], sys.argv[2]
    if len(sys.argv) > 3 and sys.argv[3] == "unlimited-int-digits":
        sys.set_int_max_str_digits(0)  # HumanEval+ expects exact big-int results (e.g. /83, /139)
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)  # candidate prints go nowhere
    os.dup2(devnull, 2)

    def send(msg: dict) -> None:
        proto.write(json.dumps(msg) + "\n")
        proto.flush()

    try:
        spec = importlib.util.spec_from_file_location("candidate_module", cand_path)
        if spec is None or spec.loader is None:
            send({"ready": False, "error": "candidate module not loadable"})
            return
        mod = importlib.util.module_from_spec(spec)
        sys.modules["candidate_module"] = mod
        spec.loader.exec_module(mod)
    except BaseException as e:  # noqa: BLE001 - report import-time failure of untrusted code
        send({"ready": False, "error": f"import failed: {type(e).__name__}"})
        return
    fn = getattr(mod, entry, None)
    if not callable(fn):
        send({"ready": False, "error": f"entry point '{entry}' missing or not callable"})
        return
    send({"ready": True})

    for line in sys.stdin:
        try:
            req = json.loads(line)
            args = ast.literal_eval(req["args"])
            kwargs = ast.literal_eval(req["kwargs"])
        except Exception:  # noqa: BLE001
            send({"id": None, "ok": False, "exc": "ProtocolError"})
            continue
        try:
            value = fn(*args, **kwargs)
            send({"id": req["id"], "ok": True, "value": repr(value)})
        except BaseException as e:  # noqa: BLE001 - untrusted code may raise anything
            send({"id": req["id"], "ok": False, "exc": type(e).__name__})


if __name__ == "__main__":
    main()
