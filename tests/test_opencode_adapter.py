"""OpenCode adapter v1 tests (docs/OPENCODE_ADAPTER_PLAN.md §5). Fake OpenCode + fake local model;
no real model calls, no API spend.

Sandbox tests need unprivileged bwrap; if it is unavailable they are SKIPPED (reported as such).
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from code_engine.opencode_adapter import (
    AdapterConfig,
    AdapterConfigError,
    ModelForwarder,
    OpenCodeAdapter,
    OpenCodeRequest,
    check_model_context,
)

FAKE = Path(__file__).resolve().parent / "fakes" / "fake_opencode.py"


def _bwrap_ok() -> bool:
    if not shutil.which("bwrap") or not Path("/usr/bin/python3").exists():
        return False
    r = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                        "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin", "/usr/bin/true"],
                       capture_output=True, check=False)
    return r.returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_ok(), reason="unprivileged bwrap not available")


# --------------------------------------------------------------------------- fakes
class FakeModel:
    """Fake local OpenAI-compatible endpoint + Ollama /api/show, recording what it receives."""

    def __init__(self, num_ctx: int | None = 32768, trained: int = 32768):
        self.requests: list[dict[str, Any]] = []
        self.num_ctx, self.trained = num_ctx, trained
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def _send(self, obj: dict) -> None:
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                outer.requests.append({"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                self._send({"object": "list", "data": [{"id": "fake-32k"}]})

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                outer.requests.append({"method": "POST", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": body.decode()})
                if self.path == "/api/show":
                    params = f"num_ctx {outer.num_ctx}" if outer.num_ctx else ""
                    self._send({"parameters": params, "model_info": {"qwen2.context_length": outer.trained}})
                else:
                    self._send({"choices": [{"message": {"content": "FAKE-MODEL-OUTPUT"}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def model():
    m = FakeModel()
    yield m
    m.close()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T")):
        subprocess.run(["git", "-C", str(r), "config", k, v], check=True)
    (r / "README.md").write_text("hello\n")
    (r / "existing.py").write_text("def existing() -> int:\n    return 1\n")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "base"], check=True)
    return r


def _adapter(model: FakeModel, tmp_path: Path, mode: str, **over: Any) -> OpenCodeAdapter:
    fake = tmp_path / "fake_opencode"
    if not fake.exists():
        shutil.copy2(FAKE, fake)
        fake.chmod(0o755)
    extra = {"FAKE_OPENCODE_MODE": mode, **over.pop("extra_env", {})}
    cfg = AdapterConfig(model_tag="fake-32k", upstream_port=model.port, opencode_bin=str(fake),
                        timeout_s=over.pop("timeout_s", 60.0), kill_grace_s=1.0, probe_timeout_s=60.0,
                        extra_env=extra, **over)
    return OpenCodeAdapter(cfg)


def _run(model: FakeModel, tmp_path: Path, repo: Path, mode: str, **over: Any):
    cancel = over.pop("cancel", None)
    return _adapter(model, tmp_path, mode, **over).run(
        OpenCodeRequest(task_id="task-oc", base_worktree=repo, prompt="implement add"), cancel=cancel)


def _events(res) -> list[dict]:
    out = []
    for line in res.stdout_tail.splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


# --------------------------------------------------------------------------- config (no sandbox)
@pytest.mark.parametrize("host", ["10.0.0.5", "8.8.8.8", "api.groq.com", "0.0.0.0"])
def test_upstream_must_be_loopback(host: str) -> None:
    with pytest.raises(AdapterConfigError):
        AdapterConfig(model_tag="m", upstream_host=host).validate()


def test_extra_env_restricted_to_fake_variables() -> None:
    with pytest.raises(AdapterConfigError, match="FAKE_OPENCODE_"):
        AdapterConfig(model_tag="m", extra_env={"GROQ_API_KEY": "x"}).validate()


def test_from_env_requires_model_and_rejects_remote_upstream() -> None:
    with pytest.raises(AdapterConfigError, match="HYDRAMEDA_OPENCODE_MODEL"):
        AdapterConfig.from_env({})
    with pytest.raises(AdapterConfigError, match="loopback"):
        AdapterConfig.from_env({"HYDRAMEDA_OPENCODE_MODEL": "m", "HYDRAMEDA_OPENCODE_UPSTREAM": "1.2.3.4:443"})
    assert AdapterConfig.from_env({"HYDRAMEDA_OPENCODE_MODEL": "m"}).upstream_port == 11434


def test_generated_config_has_no_mcp_and_denies_tools() -> None:  # plan test 14
    cfg = OpenCodeAdapter(AdapterConfig(model_tag="fake-32k")).opencode_config()
    assert cfg["mcp"] == {}
    assert cfg["model"] == "hydrameda-local/fake-32k"
    for k in ("bash", "webfetch", "external_directory", "doom_loop"):
        assert cfg["permission"][k] == "deny"
    assert cfg["provider"]["hydrameda-local"]["options"]["baseURL"] == "http://127.0.0.1:18080/v1"


def test_bwrap_profile_isolation_flags(tmp_path: Path) -> None:
    a = OpenCodeAdapter(AdapterConfig(model_tag="fake-32k"))
    argv = a.bwrap_argv(tmp_path, tmp_path / "work", "run", ["x"], [], [])
    assert "--unshare-all" in argv and "--share-net" not in argv and "--clearenv" in argv
    assert "--die-with-parent" in argv
    i = argv.index("--ro-bind", argv.index(str(tmp_path / "cfg" / "opencode.json")) - 1)
    assert argv[i + 2] == "/run/hydrameda/opencode.json"
    env = {argv[k + 1]: argv[k + 2] for k, v in enumerate(argv) if v == "--setenv"}
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1" and env["OPENCODE_CONFIG"] == "/run/hydrameda/opencode.json"
    assert not any(t in k for k in env for t in ("KEY", "TOKEN", "SECRET"))


@pytest.mark.parametrize("num_ctx, trained, ok", [
    (None, 32768, True), (32768, 32768, True), (64000, 32768, False), (32768, 16384, False), (8192, 16384, True),
])
def test_context_policy(num_ctx: int | None, trained: int, ok: bool) -> None:
    show = lambda tag: {"parameters": f"num_ctx {num_ctx}" if num_ctx else "",
                        "model_info": {"qwen2.context_length": trained}}
    reason = check_model_context(AdapterConfig(model_tag="m"), show)
    assert (reason is None) is ok, reason


def test_context_policy_refuses_when_metadata_unreadable() -> None:
    def boom(tag: str) -> dict:
        raise OSError("down")
    assert "cannot read model metadata" in (check_model_context(AdapterConfig(model_tag="m"), boom) or "")


def test_live_64k_tag_would_be_refused_by_shape() -> None:
    """Shape of the real `ollama /api/show` for qwen2.5-coder-3b-64k (recorded 2026-12-26)."""
    real = {"parameters": "num_ctx                        64000", "model_info": {"qwen2.context_length": 32768}}
    assert "64000" in (check_model_context(AdapterConfig(model_tag="qwen2.5-coder-3b-64k"), lambda t: real) or "")


# --------------------------------------------------------------------------- forwarder (no sandbox)
def _fwd_request(sock_path: Path, raw: bytes) -> bytes:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    s.connect(str(sock_path))
    s.sendall(raw)
    data = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    return data


def test_forwarder_route_filter_and_auth_stripping(model: FakeModel, tmp_path: Path) -> None:  # plan test 18
    sock = tmp_path / "m.sock"
    fwd = ModelForwarder(sock, AdapterConfig(model_tag="m", upstream_port=model.port,
                                             upstream_auth_header="Bearer host-side-key"))
    try:
        body = b'{"model":"m","messages":[]}'
        ok = _fwd_request(sock, b"POST /v1/chat/completions HTTP/1.1\r\nHost: evil\r\nAuthorization: Bearer sandbox\r\n"
                                b"Content-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        assert ok.startswith((b"HTTP/1.0 200", b"HTTP/1.1 200"))
        got = model.requests[-1]
        assert got["headers"]["authorization"] == "Bearer host-side-key"
        assert got["headers"]["host"] == f"127.0.0.1:{model.port}"
        for bad in (b"GET /api/tags HTTP/1.1\r\n\r\n", b"POST /api/pull HTTP/1.1\r\nContent-Length: 0\r\n\r\n",
                    b"GET /v1/models/../../api/tags HTTP/1.1\r\n\r\n", b"DELETE /v1/models HTTP/1.1\r\n\r\n"):
            assert _fwd_request(sock, bad).startswith(b"HTTP/1.1 403")
        chunked = _fwd_request(sock, b"POST /v1/chat/completions HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        assert chunked.startswith(b"HTTP/1.1 400")
        assert len([r for r in model.requests if r["path"] != "/v1/chat/completions"]) == 0
    finally:
        fwd.close()


# --------------------------------------------------------------------------- sandboxed runs
@needs_bwrap
def test_write_ok_produces_changes_via_forwarder(model, tmp_path, repo) -> None:  # plan test 1
    res = _run(model, tmp_path, repo, "write_ok")
    assert res.status == "OK", (res.detail, res.stderr_tail)
    files = {c["file_path"]: c for c in res.changes}
    assert set(files) == {"module.py", "test_module.py"}
    assert all(c["operation"] == "CREATE" for c in res.changes)
    assert "FAKE-MODEL-OUTPUT" in files["module.py"]["proposed_content"]  # came through the forwarder
    assert not (repo / "module.py").exists(), "adapter must never write into the task worktree"
    chat = [r for r in model.requests if r["path"] == "/v1/chat/completions"]
    assert chat and "authorization" not in chat[-1]["headers"]  # sandbox's header stripped
    assert res.agent_claims["note"].startswith("telemetry only")


@needs_bwrap
def test_modify_existing_is_modify(model, tmp_path, repo) -> None:
    res = _run(model, tmp_path, repo, "modify_existing")
    assert res.status == "OK" and res.changes[0]["operation"] == "MODIFY"


@needs_bwrap
@pytest.mark.parametrize("mode", ["write_conftest", "write_pth", "write_record", "write_shadow_pkg"])
def test_harness_and_shadow_files_rejected(model, tmp_path, repo, mode) -> None:  # plan tests 2, 3
    res = _run(model, tmp_path, repo, mode)
    assert res.status == "REJECTED_CHANGES" and res.changes == []
    assert res.rejected_paths
    assert not any((repo / p).exists() for p in ("conftest.py", "evil.pth", "flask"))


@needs_bwrap
def test_symlinks_rejected(model, tmp_path, repo) -> None:  # plan test 4
    res = _run(model, tmp_path, repo, "symlink_escape")
    assert res.status == "REJECTED_CHANGES"
    assert any("symlink" in r for r in res.rejected_paths)


@needs_bwrap
def test_traversal_cannot_touch_host(model, tmp_path, repo) -> None:  # plan test 5
    canary = tmp_path / "canary.txt"
    canary.write_text("original\n")
    res = _run(model, tmp_path, repo, "traversal", extra_env={"FAKE_OPENCODE_CANARY": str(canary)})
    assert canary.read_text() == "original\n"
    assert not (tmp_path / "outside.txt").exists()
    ev = next(e for e in _events(res) if e.get("type") == "traversal")["results"]
    assert ev["/run/hydrameda/opencode.json"] != "written"
    assert res.status == "OK" and [c["file_path"] for c in res.changes] == ["module.py"]


@needs_bwrap
def test_hang_times_out_and_leaves_no_process(model, tmp_path, repo) -> None:  # plan test 6
    marker = f"hang-{uuid.uuid4().hex}"
    res = _run(model, tmp_path, repo, "hang", timeout_s=3.0, extra_env={"FAKE_OPENCODE_MARKER": marker})
    assert res.status == "TIMEOUT"
    time.sleep(0.5)
    left = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True, check=False)
    assert left.stdout.strip() == "", f"leftover sandbox processes: {left.stdout}"
    assert not list(Path(tmp_path).glob("hydrameda-oc-*"))


@needs_bwrap
def test_cancel(model, tmp_path, repo) -> None:  # plan test 7
    cancel = threading.Event()
    threading.Timer(3.0, cancel.set).start()
    t0 = time.monotonic()
    res = _run(model, tmp_path, repo, "hang", timeout_s=60.0, cancel=cancel)
    assert res.status == "CANCELLED"
    assert time.monotonic() - t0 < 15


@needs_bwrap
def test_nonzero_exit_is_process_error_and_redacted(model, tmp_path, repo) -> None:  # plan test 8
    res = _run(model, tmp_path, repo, "exit_nonzero")
    assert res.status == "PROCESS_ERROR" and res.exit_code == 3
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in res.stderr_tail


@needs_bwrap
def test_claimed_success_without_changes(model, tmp_path, repo) -> None:  # plan test 9
    res = _run(model, tmp_path, repo, "claims_success_no_changes")
    assert res.status == "NO_CHANGES" and res.changes == []


@needs_bwrap
def test_huge_output_is_bounded(model, tmp_path, repo) -> None:  # plan test 10
    res = _run(model, tmp_path, repo, "huge_output", max_output_bytes=100_000)
    assert res.status == "OK" and len(res.stdout_tail) <= 8000


@needs_bwrap
def test_sandbox_env_has_no_secrets(model, tmp_path, repo, monkeypatch) -> None:  # plan test 11
    monkeypatch.setenv("GROQ_API_KEY", "gsk_" + "a" * 40)
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-hydrameda-test-master")
    res = _run(model, tmp_path, repo, "env_probe", extra_env={"FAKE_OPENCODE_HOST_HOME": str(Path.home())})
    ev = next(e for e in _events(res) if e.get("type") == "env")
    assert not any(t in k for k in ev["env"] for t in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
    assert ev["home_listing"] == [] and ev["host_home_visible"] is False


@needs_bwrap
def test_bwrap_missing_is_sandbox_unavailable(model, tmp_path, repo) -> None:  # plan test 12
    res = _run(model, tmp_path, repo, "write_ok", bwrap_bin="bwrap-does-not-exist")
    assert res.status == "SANDBOX_UNAVAILABLE"
    assert not [r for r in model.requests if r["path"] == "/v1/chat/completions"]


@needs_bwrap
def test_model_mismatch_is_refused(model, tmp_path, repo) -> None:  # plan test 15
    res = _run(model, tmp_path, repo, "model_mismatch")
    assert res.status == "PROCESS_ERROR" and "resolved model" in res.detail


@needs_bwrap
def test_extra_config_source_is_refused(model, tmp_path, repo) -> None:
    res = _run(model, tmp_path, repo, "extra_config_source")
    assert res.status == "PROCESS_ERROR" and "config sources" in res.detail


@needs_bwrap
def test_network_only_reaches_forwarder(model, tmp_path, repo) -> None:  # plan test 16
    res = _run(model, tmp_path, repo, "net_probe", extra_env={"FAKE_OPENCODE_HOST_PORT": str(model.port)})
    ev = next(e for e in _events(res) if e.get("type") == "net")
    assert ev["direct_host_upstream"] is False and ev["internet"] is False
    assert ev["forwarder_models"] is True and ev["forwarder_other_route"] == 403
    assert ev["interfaces"] in ([], ["lo"])


@needs_bwrap
def test_deletions_rejected(model, tmp_path, repo) -> None:  # plan test 17
    res = _run(model, tmp_path, repo, "delete_file")
    assert res.status == "REJECTED_CHANGES" and "deletions are not supported in v1" in res.detail
    assert (repo / "README.md").exists()


@needs_bwrap
def test_context_policy_blocks_before_launch(tmp_path, repo) -> None:
    big = FakeModel(num_ctx=64000, trained=32768)
    try:
        res = _run(big, tmp_path, repo, "write_ok")
        assert res.status == "MODEL_UNAVAILABLE" and "num_ctx 64000" in res.detail
        assert not [r for r in big.requests if r["path"] == "/v1/chat/completions"]
    finally:
        big.close()


@needs_bwrap
def test_model_endpoint_down_is_model_unavailable(tmp_path, repo) -> None:
    dead = FakeModel()
    port = dead.port
    dead.close()
    res = _adapter(dead, tmp_path, "write_ok", check_context=False).run(
        OpenCodeRequest(task_id="task-oc", base_worktree=repo, prompt="x"))
    assert res.status == "MODEL_UNAVAILABLE", (res.detail, port)
