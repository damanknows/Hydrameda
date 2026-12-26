"""Trusted HumanEval runner. Executes INSIDE the Docker sandbox. Stdlib only.

Trust model
-----------
* This parent process runs the OFFICIAL prompt helpers and `check(candidate)`.
* The generated code never runs in this process. It runs in a child process
  (`humaneval_child.py`); `candidate` here is a proxy that sends literal arguments to the child and
  receives `repr()` values back, which are parsed with `ast.literal_eval` (data only, no code).
* Before reading the request (official test + nonce) from stdin, this process makes itself
  non-dumpable (prctl PR_SET_DUMPABLE=0). Together with the kernel's Yama ptrace_scope>=1 and
  --cap-drop ALL, the child cannot read this process's memory, environment or file descriptors,
  so it can neither read the answer key nor write to this process's stdout.
* The official test never touches the filesystem the child can read; it arrives on stdin.
* The only verdict channel is one line on this process's stdout:
      HE-RESULT <nonce> <json>
  The nonce is random per run and known only to the host and this process.
* Any child misbehaviour (early exit, crash, garbage, killing us, hanging) can only produce a
  missing or failing verdict, never a pass.
"""
from __future__ import annotations

import ast
import ctypes
import json
import os
import select
import subprocess
import sys
import time

PR_SET_DUMPABLE = 4
CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "humaneval_child.py")


class CandidateFailure(Exception):
    """The candidate raised, crashed, timed out or returned non-literal data."""


class _Proxy:
    def __init__(self, entry_point: str, candidate_path: str, call_timeout: float, ready_timeout: float,
                 max_response_bytes: int = 8_000_000, unlimited_int_digits: bool = False):
        self.call_timeout = call_timeout
        self.max_response_bytes = max_response_bytes
        self.calls = 0
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-B", CHILD, candidate_path, entry_point,
             "unlimited-int-digits" if unlimited_int_digits else "default"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            close_fds=True, start_new_session=True,
        )
        self._buf = b""
        ready = self._read_msg(ready_timeout)
        if not ready.get("ready"):
            self.close()
            raise _InterfaceError(ready.get("error", "candidate did not start"))

    def _read_msg(self, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        assert self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _Timeout(f"no response within {timeout}s")
            r, _, _ = select.select([fd], [], [], remaining)
            if not r:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise CandidateFailure("candidate process exited")
            self._buf += chunk
            if len(self._buf) > self.max_response_bytes:
                raise CandidateFailure("candidate response too large")
        line, self._buf = self._buf.split(b"\n", 1)
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise CandidateFailure("malformed response from candidate") from None
        if not isinstance(msg, dict):
            raise CandidateFailure("malformed response from candidate")
        return msg

    def __call__(self, *args, **kwargs):
        self.calls += 1
        req = {"id": self.calls, "args": repr(args), "kwargs": repr(kwargs)}
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            raise CandidateFailure("candidate process exited") from None
        msg = self._read_msg(self.call_timeout)
        if msg.get("id") != self.calls:
            raise CandidateFailure("out-of-order response from candidate")
        if not msg.get("ok"):
            raise CandidateFailure(f"candidate raised {msg.get('exc', 'Exception')}")
        try:
            return ast.literal_eval(msg.get("value", ""))
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            raise CandidateFailure("candidate returned a non-literal value") from None

    def close(self) -> None:
        try:
            os.killpg(self.proc.pid, 9)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


class _InterfaceError(Exception):
    pass


class _Timeout(Exception):
    pass


def main() -> int:
    # Become non-dumpable BEFORE the answer key (test) and nonce are in memory.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        print("HE-FATAL prctl failed", flush=True)
        return 3
    req = json.loads(sys.stdin.read())
    nonce = req["nonce"]
    started = time.monotonic()
    result = {"status": "FAIL", "detail": "", "calls": 0}
    proxy = None
    try:
        if req.get("numpy_shim"):
            # HumanEval+ tests import numpy for allclose(); the image has none. Load the trusted
            # stdlib shim by explicit path into THIS process only (see np_shim.py).
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "numpy", os.path.join(os.path.dirname(os.path.abspath(__file__)), "np_shim.py"))
            assert spec is not None and spec.loader is not None
            shim = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(shim)
            sys.modules["numpy"] = shim
        unlimited_ints = bool(req.get("unlimited_int_digits"))
        if unlimited_ints:
            sys.set_int_max_str_digits(0)
        ns: dict = {"__name__": "__humaneval_official__"}
        # Trusted official prompt helpers and test, inside the sandbox (never the generated code).
        exec(compile(req["prompt"], "<official-prompt>", "exec"), ns)  # noqa: S102
        exec(compile(req["test"], "<official-test>", "exec"), ns)  # noqa: S102
        check = ns["check"]
        proxy = _Proxy(req["entry_point"], req["candidate_path"],
                       float(req.get("call_timeout", 10.0)), float(req.get("ready_timeout", 20.0)),
                       int(req.get("max_response_bytes", 8_000_000)), unlimited_ints)
        # Official harness semantics: it execs prompt + completion + test, so the entry-point name
        # refers to the candidate's implementation (e.g. HumanEval/33's check() calls sort_third()).
        ns[req["entry_point"]] = proxy
        check(proxy)
        result = {"status": "PASS", "detail": "official check() passed"}
    except _InterfaceError as e:
        result = {"status": "WRONG_INTERFACE", "detail": str(e)[:500]}
    except _Timeout as e:
        result = {"status": "TIMEOUT", "detail": str(e)[:500]}
    except AssertionError:
        result = {"status": "FAIL", "detail": "official assertion failed"}
    except CandidateFailure as e:
        result = {"status": "FAIL", "detail": str(e)[:500]}
    except Exception as e:  # noqa: BLE001 - any other error inside check() is a failure
        result = {"status": "FAIL", "detail": f"{type(e).__name__}: {str(e)[:300]}"}
    finally:
        if proxy is not None:
            result["calls"] = proxy.calls
            proxy.close()
    result["duration_s"] = round(time.monotonic() - started, 3)
    sys.stdout.write(f"HE-RESULT {nonce} {json.dumps(result, sort_keys=True)}\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
