"""
Hydrameda Code Engine: OpenCode execution adapter (v1).

OpenCode is a *generator*. This adapter runs it in a throwaway staging copy of the task
worktree, inside bwrap with its own network namespace, and turns whatever it wrote into a
`changes` list that the caller must still send through PatchEngine -> VerificationPipeline ->
human approval -> SafeConsolidator. Nothing OpenCode says is evidence; exit 0 is not success.

Design and decisions: docs/OPENCODE_ADAPTER_PLAN.md (§2, §8). Summary:
  * staging copy without .git; Hydrameda computes the diff itself; deletions rejected (v1)
  * bwrap --unshare-all (own netns, no host loopback, no internet), tmpfs $HOME, clearenv,
    read-only config outside the workdir (OPENCODE_CONFIG + OPENCODE_DISABLE_PROJECT_CONFIG)
  * the only egress is a bind-mounted unix socket to ModelForwarder, which talks to ONE fixed
    loopback model endpoint, allows only POST /v1/chat/completions and GET /v1/models, and keeps
    any credentials on the host side
  * fail-closed preflight probe in the same sandbox profile before every run
  * local model context must be <= 32K and <= the model's trained context
  * no MCP servers, shell/webfetch/external_directory denied, no --auto
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from .patch_validator import PatchValidator, ValidationError

try:
    from hydra_router.exceptions import redact_credentials
except ImportError:  # pragma: no cover - fallback when hydra_router is not importable
    def redact_credentials(text: str) -> str:
        return text

Status = Literal["OK", "TIMEOUT", "CANCELLED", "PROCESS_ERROR", "SANDBOX_UNAVAILABLE",
                 "MODEL_UNAVAILABLE", "NO_CHANGES", "REJECTED_CHANGES"]

LAUNCHER = Path(__file__).resolve().parent / "opencode_sandbox_launcher.py"
SANDBOX_DIR = "/run/hydrameda"
SANDBOX_HOME = "/home/sandbox"
MAX_CONTEXT_TOKENS = 32768
ALLOWED_MODEL_ROUTES = frozenset({("POST", "/v1/chat/completions"), ("GET", "/v1/models")})


class AdapterConfigError(ValueError):
    """Unsafe or incomplete adapter configuration."""


@dataclass(frozen=True)
class AdapterConfig:
    model_tag: str                                   # e.g. "qwen2.5-coder-3b-32k"
    provider_id: str = "hydrameda-local"
    upstream_host: str = "127.0.0.1"                 # MUST be loopback: never a cloud endpoint
    upstream_port: int = 11434                       # local Ollama (OpenAI-compatible /v1)
    upstream_auth_header: str | None = None          # added host-side; never enters the sandbox
    sandbox_port: int = 18080
    opencode_bin: str = "/usr/bin/opencode"
    bwrap_bin: str = "bwrap"
    sandbox_python: str = "/usr/bin/python3"
    timeout_s: float = 600.0
    kill_grace_s: float = 10.0
    probe_timeout_s: float = 90.0
    max_output_bytes: int = 2_000_000
    max_file_bytes: int = 1_000_000
    max_workspace_bytes: int = 300_000_000
    max_model_request_bytes: int = 4_000_000
    max_model_response_bytes: int = 32_000_000
    model_request_timeout_s: float = 300.0
    check_context: bool = True
    extra_env: dict[str, str] = field(default_factory=dict)  # tests only (e.g. fake modes); no secrets

    def validate(self) -> None:
        try:
            ip = ipaddress.ip_address(self.upstream_host)
        except ValueError:
            raise AdapterConfigError(f"upstream_host must be an IP literal, got {self.upstream_host!r}") from None
        if not ip.is_loopback:
            raise AdapterConfigError(f"upstream_host must be loopback (local model only), got {ip}")
        if not self.model_tag or "/" in self.model_tag or any(c.isspace() for c in self.model_tag):
            raise AdapterConfigError(f"invalid model_tag {self.model_tag!r}")
        if not self.provider_id.replace("-", "").isalnum():
            raise AdapterConfigError(f"invalid provider_id {self.provider_id!r}")
        for k in self.extra_env:
            if not k.startswith("FAKE_OPENCODE_"):
                raise AdapterConfigError(f"extra_env only allows FAKE_OPENCODE_* (tests), got {k!r}")

    @property
    def model_ref(self) -> str:
        return f"{self.provider_id}/{self.model_tag}"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AdapterConfig:
        e = dict(os.environ if env is None else env)
        tag = e.get("HYDRAMEDA_OPENCODE_MODEL", "").strip()
        if not tag:
            raise AdapterConfigError("HYDRAMEDA_OPENCODE_MODEL is required for the opencode backend")
        upstream = e.get("HYDRAMEDA_OPENCODE_UPSTREAM", "127.0.0.1:11434")
        host, _, port = upstream.rpartition(":")
        cfg = cls(model_tag=tag, upstream_host=host.strip("[]") or "127.0.0.1", upstream_port=int(port),
                  timeout_s=float(e.get("HYDRAMEDA_OPENCODE_TIMEOUT", "600")),
                  opencode_bin=e.get("HYDRAMEDA_OPENCODE_BIN", "/usr/bin/opencode"))
        cfg.validate()
        return cfg


@dataclass(frozen=True)
class OpenCodeRequest:
    task_id: str
    base_worktree: Path
    prompt: str


@dataclass
class OpenCodeResult:
    status: Status
    changes: list[dict[str, Any]] = field(default_factory=list)
    exit_code: int | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""
    agent_claims: dict[str, Any] = field(default_factory=dict)
    duration_s: float = 0.0
    rejected_paths: list[str] = field(default_factory=list)
    detail: str = ""
    model_log: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


# ============================================================================ model forwarder
class ModelForwarder:
    """Host-side unix-socket -> single fixed loopback endpoint. One request per connection."""

    def __init__(self, sock_path: Path, cfg: AdapterConfig):
        self.sock_path = sock_path
        self.cfg = cfg
        self.log: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        self._srv.listen(16)
        self._stop = False
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        try:
            self._srv.close()
        except OSError:
            pass

    def _record(self, **entry: Any) -> None:
        with self._lock:
            self.log.append(entry)

    def _accept_loop(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _reply(conn: socket.socket, code: int, msg: str) -> None:
        body = json.dumps({"error": msg}).encode()
        conn.sendall(f"HTTP/1.1 {code} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                     f"Connection: close\r\n\r\n".encode() + body)

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(self.cfg.model_request_timeout_s)
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                head += chunk
                if len(head) > 65536:
                    self._reply(conn, 431, "request head too large")
                    return
            raw_head, rest = head.split(b"\r\n\r\n", 1)
            lines = raw_head.decode("latin-1").split("\r\n")
            try:
                method, target, _version = lines[0].split(" ", 2)
            except ValueError:
                self._reply(conn, 400, "bad request line")
                return
            path = target.split("?", 1)[0]
            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if (method, path) not in ALLOWED_MODEL_ROUTES:
                self._record(method=method, path=path, status=403)
                self._reply(conn, 403, "route not allowed by Hydrameda model forwarder")
                return
            if "transfer-encoding" in headers:
                self._reply(conn, 400, "chunked request bodies not supported")
                return
            length = int(headers.get("content-length", "0") or 0)
            if length < 0 or length > self.cfg.max_model_request_bytes:
                self._reply(conn, 413, "request body too large")
                return
            body = rest
            while len(body) < length:
                chunk = conn.recv(min(65536, length - len(body)))
                if not chunk:
                    break
                body += chunk
            body = body[:length]
            out_headers = {k: v for k, v in headers.items()
                           if k not in ("host", "authorization", "connection", "proxy-authorization",
                                        "keep-alive", "content-length", "cookie")}
            out_headers["host"] = f"{self.cfg.upstream_host}:{self.cfg.upstream_port}"
            out_headers["connection"] = "close"
            out_headers["content-length"] = str(len(body))
            if self.cfg.upstream_auth_header:
                out_headers["authorization"] = self.cfg.upstream_auth_header
            req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in out_headers.items()) + "\r\n"
            up = socket.create_connection((self.cfg.upstream_host, self.cfg.upstream_port),
                                          timeout=self.cfg.model_request_timeout_s)
            sent = 0
            status_line = ""
            try:
                up.sendall(req.encode("latin-1") + body)
                while True:
                    data = up.recv(65536)
                    if not data:
                        break
                    if not status_line:
                        status_line = data.split(b"\r\n", 1)[0].decode("latin-1", "replace")
                    sent += len(data)
                    if sent > self.cfg.max_model_response_bytes:
                        break
                    conn.sendall(data)
            finally:
                up.close()
            self._record(method=method, path=path, request_bytes=len(body), response_bytes=sent,
                         status=status_line[:40])
        except OSError as e:
            self._record(error=type(e).__name__)
        finally:
            try:
                conn.close()
            except OSError:
                pass


# ============================================================================ context policy
def check_model_context(cfg: AdapterConfig, show: Callable[[str], dict[str, Any]] | None = None) -> str | None:
    """Returns None if the local model's context is acceptable, else the refusal reason.

    Uses Ollama's /api/show (metadata only, no generation). Refuses num_ctx > min(32K, trained).
    """
    def _default_show(tag: str) -> dict[str, Any]:
        req = urllib.request.Request(
            f"http://{cfg.upstream_host}:{cfg.upstream_port}/api/show",
            data=json.dumps({"model": tag}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        info = (show or _default_show)(cfg.model_tag)
    except Exception as e:  # noqa: BLE001 - endpoint down or model missing -> refuse
        return f"cannot read model metadata for {cfg.model_tag!r}: {type(e).__name__}"
    trained = None
    for k, v in (info.get("model_info") or {}).items():
        if k.endswith(".context_length") and isinstance(v, int):
            trained = v
    limit = min(MAX_CONTEXT_TOKENS, trained) if trained else MAX_CONTEXT_TOKENS
    num_ctx = None
    for line in str(info.get("parameters", "")).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "num_ctx" and parts[1].isdigit():
            num_ctx = int(parts[1])
    if num_ctx is not None and num_ctx > limit:
        return (f"model {cfg.model_tag!r} sets num_ctx {num_ctx} > allowed {limit} "
                f"(cap {MAX_CONTEXT_TOKENS}, trained {trained}); create a <=32K tag")
    return None


# ============================================================================ adapter
class OpenCodeAdapter:
    def __init__(self, cfg: AdapterConfig, show_model: Callable[[str], dict[str, Any]] | None = None):
        cfg.validate()
        self.cfg = cfg
        self._show_model = show_model

    # ---------------------------------------------------------------- config & sandbox profile
    def opencode_config(self) -> dict[str, Any]:
        return {
            "$schema": "https://opencode.ai/config.json",
            "model": self.cfg.model_ref,
            "provider": {self.cfg.provider_id: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Hydrameda local model (via forwarder)",
                "options": {"baseURL": f"http://127.0.0.1:{self.cfg.sandbox_port}/v1"},
                "models": {self.cfg.model_tag: {"name": self.cfg.model_tag}},
            }},
            "mcp": {},
            "permission": {"edit": "allow", "bash": "deny", "webfetch": "deny",
                           "external_directory": "deny", "doom_loop": "deny"},
        }

    def bwrap_argv(self, run_dir: Path, staging: Path, mode: str, inner: list[str],
                   forbidden_paths: list[str], forbidden_targets: list[tuple[str, int]]) -> list[str]:
        argv = [self.cfg.bwrap_bin, "--unshare-all", "--die-with-parent", "--new-session",
                "--ro-bind", "/usr", "/usr"]
        for link, target in (("/lib", "usr/lib"), ("/lib64", "usr/lib64"), ("/bin", "usr/bin"), ("/sbin", "usr/sbin")):
            argv += ["--symlink", target, link]
        for f in ("/etc/passwd", "/etc/group", "/etc/nsswitch.conf", "/etc/localtime"):
            if os.path.exists(f):
                argv += ["--ro-bind", f, f]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home", "--dir", SANDBOX_HOME,
                 "--bind", str(staging), "/work", "--chdir", "/work",
                 "--dir", SANDBOX_DIR,
                 "--ro-bind", str(run_dir / "cfg" / "opencode.json"), f"{SANDBOX_DIR}/opencode.json",
                 "--ro-bind", str(LAUNCHER), f"{SANDBOX_DIR}/launcher.py",
                 "--ro-bind", str(Path(self.cfg.opencode_bin).resolve()), f"{SANDBOX_DIR}/opencode",
                 "--bind", str(run_dir / "sock"), f"{SANDBOX_DIR}/sock",
                 "--clearenv"]
        env = {
            "HOME": SANDBOX_HOME, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "OPENCODE_CONFIG": f"{SANDBOX_DIR}/opencode.json",
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_DISABLE_FREE_MODELS": "1",
            "HYD_LISTEN_PORT": str(self.cfg.sandbox_port), "HYD_MODEL_SOCK": f"{SANDBOX_DIR}/sock/model.sock",
            "HYD_FORBIDDEN_PATHS": json.dumps(forbidden_paths),
            "HYD_FORBIDDEN_TARGETS": json.dumps([[h, p] for h, p in forbidden_targets]),
            **self.cfg.extra_env,
        }
        for k, v in env.items():
            argv += ["--setenv", k, v]
        argv += [self.cfg.sandbox_python, "-I", "-B", f"{SANDBOX_DIR}/launcher.py", mode, "--", *inner]
        return argv

    # ---------------------------------------------------------------- staging
    def _snapshot(self, wt: Path, staging: Path) -> dict[str, str]:
        res = subprocess.run(["git", "-C", str(wt), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=False)
        if res.returncode != 0:
            raise RuntimeError("base worktree is not a git work tree")
        snap: dict[str, str] = {}
        total = 0
        for raw in res.stdout.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", "surrogateescape")
            src = wt / rel
            try:
                st = src.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue  # symlinks etc. are not exposed to OpenCode
            total += st.st_size
            if total > self.cfg.max_workspace_bytes:
                raise RuntimeError("workspace too large for staging")
            data = src.read_bytes()
            dst = staging / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            snap[PurePosixPath(rel).as_posix()] = hashlib.sha256(data).hexdigest()
        return snap

    def _diff(self, staging: Path, snap: dict[str, str], wt: Path) -> tuple[list[dict[str, Any]], list[str], list[str]]:
        changes: list[dict[str, Any]] = []
        rejected: list[str] = []
        seen: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(staging, followlinks=False):
            for name in list(dirnames):
                p = Path(dirpath) / name
                if p.is_symlink():
                    rejected.append(f"{p.relative_to(staging).as_posix()}: symlink not allowed")
                    dirnames.remove(name)
            for name in filenames:
                p = Path(dirpath) / name
                rel = p.relative_to(staging).as_posix()
                seen.add(rel)
                st = p.lstat()
                if stat.S_ISLNK(st.st_mode):
                    rejected.append(f"{rel}: symlink not allowed")
                    continue
                if not stat.S_ISREG(st.st_mode):
                    rejected.append(f"{rel}: not a regular file")
                    continue
                if st.st_size > self.cfg.max_file_bytes:
                    rejected.append(f"{rel}: file too large ({st.st_size} bytes)")
                    continue
                data = p.read_bytes()
                if snap.get(rel) == hashlib.sha256(data).hexdigest():
                    continue
                try:
                    content = data.decode("utf-8")
                except UnicodeDecodeError:
                    rejected.append(f"{rel}: not valid UTF-8")
                    continue
                op = "MODIFY" if (wt / rel).is_file() and not (wt / rel).is_symlink() else "CREATE"
                changes.append({"file_path": rel, "operation": op, "proposed_content": content, "authorized": True})
        deleted = sorted(set(snap) - seen)
        return changes, rejected, deleted

    def _prevalidate(self, wt: Path, changes: list[dict[str, Any]]) -> list[str]:
        validator = PatchValidator(wt, allow_delete=False)
        pending = {c["file_path"] for c in changes}
        problems = []
        for c in changes:
            try:
                validator.validate_path_safety(c["file_path"])
                validator.check_import_shadowing(c["file_path"], pending)
            except ValidationError as e:
                problems.append(f"{c['file_path']}: {e}")
        return problems

    # ---------------------------------------------------------------- process control
    def _spawn(self, argv: list[str], stdin_data: bytes | None, deadline: float,
               cancel: threading.Event | None) -> tuple[str, int | None, bytes, bytes]:
        """Returns (outcome, exit_code, stdout, stderr); outcome in done|timeout|cancelled|error."""
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError as e:
            return "error", None, b"", str(e).encode()
        bufs = {"out": bytearray(), "err": bytearray()}
        cap = self.cfg.max_output_bytes

        def reader(stream: Any, key: str) -> None:
            for chunk in iter(lambda: stream.read(65536), b""):
                b = bufs[key]
                b.extend(chunk)
                if len(b) > cap:
                    del b[: len(b) - cap]

        assert proc.stdout is not None and proc.stderr is not None
        threads = [threading.Thread(target=reader, args=(proc.stdout, "out"), daemon=True),
                   threading.Thread(target=reader, args=(proc.stderr, "err"), daemon=True)]
        for t in threads:
            t.start()
        if stdin_data is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_data)
                proc.stdin.close()
            except OSError:
                pass
        outcome = "done"
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                outcome = "cancelled"
                break
            if time.monotonic() > deadline:
                outcome = "timeout"
                break
            time.sleep(0.05)
        if outcome != "done":
            self._kill_group(proc)
        for t in threads:
            t.join(timeout=5)
        return outcome, proc.returncode, bytes(bufs["out"]), bytes(bufs["err"])

    def _kill_group(self, proc: subprocess.Popen[bytes]) -> None:
        for sig, wait in ((signal.SIGTERM, self.cfg.kill_grace_s), (signal.SIGKILL, 5.0)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                return
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue

    # ---------------------------------------------------------------- preflight
    def _validate_probe(self, payload: dict[str, Any]) -> str | None:
        if payload.get("net_interfaces") not in (["lo"], []):
            return f"sandbox has network interfaces {payload.get('net_interfaces')}"
        if payload.get("forbidden_reachable"):
            return f"forbidden network targets reachable: {payload['forbidden_reachable']}"
        if payload.get("forbidden_paths_visible"):
            return f"host paths visible in sandbox: {payload['forbidden_paths_visible']}"
        if payload.get("config_writable"):
            return "OpenCode config is writable inside the sandbox"
        if not (payload.get("forwarder") or {}).get("ok"):
            return f"MODEL:model endpoint not reachable via forwarder ({payload.get('forwarder')})"
        secret_like = [k for k in payload.get("env_keys", [])
                       if any(t in k.upper() for t in ("KEY", "TOKEN", "SECRET", "PASSWORD"))]
        if secret_like:
            return f"credential-like variables inside sandbox: {secret_like}"
        return self._validate_resolved_config((payload.get("debug_config") or {}).get("stdout", ""))

    def _validate_resolved_config(self, raw: str) -> str | None:
        try:
            start = raw.index("[")
            sources = json.loads(raw[start:])
        except (ValueError, json.JSONDecodeError):
            return "CONFIG:could not parse `opencode debug config` output"
        docs = [s for s in sources if isinstance(s, dict) and s.get("type") == "document"]
        if len(docs) != 1 or docs[0].get("path") != f"{SANDBOX_DIR}/opencode.json":
            return f"CONFIG:unexpected config sources {[d.get('path') for d in docs]}"
        for s in sources:
            if isinstance(s, dict) and s.get("type") == "directory" and not str(s.get("path", "")).startswith(SANDBOX_HOME):
                return f"CONFIG:unexpected config directory {s.get('path')}"
        info = docs[0].get("info") or {}
        model = info.get("model") or {}
        if (model.get("providerID"), model.get("model")) != (self.cfg.provider_id, self.cfg.model_tag):
            return f"CONFIG:resolved model {model} != requested {self.cfg.model_ref}"
        if info.get("mcp") not in ({}, None):
            return "CONFIG:MCP servers configured"
        perms = {(p.get("action"), p.get("effect")) for p in info.get("permissions", []) if isinstance(p, dict)}
        for action in ("shell", "webfetch", "external_directory"):
            if (action, "deny") not in perms:
                return f"CONFIG:{action} is not denied"
        base = (((info.get("providers") or {}).get(self.cfg.provider_id) or {}).get("settings") or {}).get("baseURL")
        if base != f"http://127.0.0.1:{self.cfg.sandbox_port}/v1":
            return f"CONFIG:unexpected baseURL {base}"
        return None

    # ---------------------------------------------------------------- main entry
    def run(self, req: OpenCodeRequest, cancel: threading.Event | None = None) -> OpenCodeResult:
        """Runs OpenCode once for `req`. Never raises for runtime failures; returns a status."""
        t0 = time.monotonic()
        try:
            result = self._run(req, cancel)
        except Exception as e:  # noqa: BLE001 - adapter boundary: report, never crash the graph node
            result = OpenCodeResult(status="PROCESS_ERROR", detail=f"adapter error: {type(e).__name__}: {e}")
        result.duration_s = round(time.monotonic() - t0, 3)
        return result

    def _run(self, req: OpenCodeRequest, cancel: threading.Event | None) -> OpenCodeResult:
        wt = Path(req.base_worktree).resolve()
        if not shutil.which(self.cfg.bwrap_bin):
            return OpenCodeResult(status="SANDBOX_UNAVAILABLE", detail=f"{self.cfg.bwrap_bin} not found")
        if not Path(self.cfg.sandbox_python).exists() or not Path(self.cfg.opencode_bin).exists():
            return OpenCodeResult(status="SANDBOX_UNAVAILABLE", detail="sandbox python or opencode binary missing")
        if self.cfg.check_context:
            reason = check_model_context(self.cfg, self._show_model)
            if reason:
                return OpenCodeResult(status="MODEL_UNAVAILABLE", detail=reason)
        base_tmp = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        run_dir = Path(tempfile.mkdtemp(prefix=f"hydrameda-oc-{req.task_id}-", dir=base_tmp))
        forwarder: ModelForwarder | None = None
        try:
            os.chmod(run_dir, 0o700)
            staging = run_dir / "work"
            (run_dir / "cfg").mkdir()
            (run_dir / "sock").mkdir(mode=0o700)
            staging.mkdir()
            try:
                snap = self._snapshot(wt, staging)
            except (RuntimeError, OSError) as e:
                return OpenCodeResult(status="PROCESS_ERROR", detail=f"staging failed: {e}")
            cfg_file = run_dir / "cfg" / "opencode.json"
            cfg_file.write_text(json.dumps(self.opencode_config(), indent=2), encoding="utf-8")
            cfg_file.chmod(0o444)
            forwarder = ModelForwarder(run_dir / "sock" / "model.sock", self.cfg)

            home = str(Path.home())
            forbidden_paths = sorted({home, str(wt), str(Path(__file__).resolve().parents[1]), str(run_dir)})
            forbidden_targets = [(self.cfg.upstream_host, self.cfg.upstream_port), ("127.0.0.1", 4000),
                                 ("1.1.1.1", 53), ("8.8.8.8", 53)]

            # ---- preflight (fail closed)
            nonce = secrets.token_hex(16)
            probe_argv = self.bwrap_argv(run_dir, staging, "probe",
                                         [f"{SANDBOX_DIR}/opencode", "debug", "config", "--standalone"],
                                         forbidden_paths, forbidden_targets)
            outcome, rc, out, err = self._spawn(probe_argv, (nonce + "\n").encode(),
                                                time.monotonic() + self.cfg.probe_timeout_s, cancel)
            if outcome == "cancelled":
                return OpenCodeResult(status="CANCELLED", detail="cancelled during preflight")
            prefix = f"HYD-PROBE {nonce} "
            lines = [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.startswith(prefix)]
            if outcome != "done" or rc != 0 or len(lines) != 1:
                return OpenCodeResult(status="SANDBOX_UNAVAILABLE", exit_code=rc,
                                      stderr_tail=self._tail(err), detail=f"preflight failed ({outcome}, rc={rc})")
            problem = self._validate_probe(json.loads(lines[0][len(prefix):]))
            if problem:
                status: Status = "SANDBOX_UNAVAILABLE"
                if problem.startswith("MODEL:"):
                    status = "MODEL_UNAVAILABLE"
                elif problem.startswith("CONFIG:"):
                    status = "PROCESS_ERROR"
                reason = problem.split(":", 1)[1] if problem.startswith(("MODEL:", "CONFIG:")) else problem
                return OpenCodeResult(status=status, detail=f"preflight: {reason}", model_log=list(forwarder.log))

            # ---- the real run
            run_argv = self.bwrap_argv(run_dir, staging, "run",
                                       [f"{SANDBOX_DIR}/opencode", "run", "--standalone", "--archived",
                                        "--format", "json", "--model", self.cfg.model_ref, "--", req.prompt],
                                       forbidden_paths, forbidden_targets)
            outcome, rc, out, err = self._spawn(run_argv, None, time.monotonic() + self.cfg.timeout_s, cancel)
            base: dict[str, Any] = {"exit_code": rc, "stdout_tail": self._tail(out), "stderr_tail": self._tail(err),
                    "agent_claims": self._claims(out), "model_log": list(forwarder.log)}
            if outcome == "timeout":
                return OpenCodeResult(status="TIMEOUT", detail=f"exceeded {self.cfg.timeout_s}s", **base)
            if outcome == "cancelled":
                return OpenCodeResult(status="CANCELLED", detail="cancelled", **base)
            if outcome == "error" or rc != 0:
                return OpenCodeResult(status="PROCESS_ERROR", detail=f"opencode exit {rc}", **base)

            changes, rejected, deleted = self._diff(staging, snap, wt)
            if deleted:
                return OpenCodeResult(status="REJECTED_CHANGES", rejected_paths=[f"{d}: deleted" for d in deleted],
                                      detail=f"deletions are not supported in v1: {deleted}", **base)
            rejected += self._prevalidate(wt, changes)
            if rejected:
                return OpenCodeResult(status="REJECTED_CHANGES", rejected_paths=rejected,
                                      detail=f"{len(rejected)} path(s) refused; nothing applied", **base)
            if not changes:
                return OpenCodeResult(status="NO_CHANGES", detail="OpenCode exited 0 without changing files", **base)
            return OpenCodeResult(status="OK", changes=changes, **base)
        finally:
            if forwarder is not None:
                forwarder.close()
            shutil.rmtree(run_dir, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def _tail(self, data: bytes, limit: int = 8000) -> str:
        return redact_credentials(data[-limit:].decode("utf-8", "replace"))

    @staticmethod
    def _claims(out: bytes) -> dict[str, Any]:
        types: Counter[str] = Counter()
        events = 0
        for line in out.decode("utf-8", "replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                events += 1
                types[str(ev.get("type", "unknown"))] += 1
        return {"events": events, "event_types": dict(types), "note": "telemetry only; not evidence"}
