"""Hermes bridge listen-address, Host-header and client-address policy."""
from __future__ import annotations

import http.client
import ipaddress
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from langgraph_engine import hermes_bridge as hb

TOKEN = "t" * 40


# --------------------------------------------------------------------------- config loading
def test_default_is_loopback_only() -> None:
    cfg = hb.load_bridge_config({})
    assert (cfg.bind, cfg.port, cfg.is_loopback) == ("127.0.0.1", 5679, True)
    assert cfg.allowed_hosts == hb.LOOPBACK_HOSTS and cfg.allowed_clients == ()


@pytest.mark.parametrize("bind", ["0.0.0.0", "::", "[::]", "::ffff:0.0.0.0"])
def test_unspecified_addresses_refused(bind: str) -> None:
    with pytest.raises(hb.BridgeConfigError, match="all interfaces"):
        hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": bind, "HYDRAMEDA_BRIDGE_TOKEN": TOKEN})


@pytest.mark.parametrize("bind, match", [
    ("localhost", "IP literal"), ("host.docker.internal", "IP literal"),
    ("8.8.8.8", "public"), ("169.254.1.1", "link-local"), ("224.0.0.1", "multicast"),
])
def test_unsafe_bind_values_refused(bind: str, match: str) -> None:
    with pytest.raises(hb.BridgeConfigError, match=match):
        hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": bind, "HYDRAMEDA_BRIDGE_TOKEN": TOKEN})


@pytest.mark.parametrize("token", ["", "short-token"])
def test_non_loopback_requires_strong_token(token: str) -> None:
    with pytest.raises(hb.BridgeConfigError, match="without HYDRAMEDA_BRIDGE_TOKEN"):
        hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": "172.17.0.1", "HYDRAMEDA_BRIDGE_TOKEN": token})


def test_loopback_does_not_require_token_at_startup() -> None:
    # Requests are still refused with 503 until a token is configured (see test_security_boundaries)
    assert hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": "127.0.0.1"}).is_loopback


def test_gateway_bind_defaults() -> None:
    cfg = hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": "172.17.0.1", "HYDRAMEDA_BRIDGE_TOKEN": TOKEN})
    assert cfg.bind == "172.17.0.1" and not cfg.is_loopback
    assert cfg.allowed_hosts == {"172.17.0.1", "host.docker.internal"}
    assert [str(n) for n in cfg.allowed_clients] == ["172.16.0.0/12"]


@pytest.mark.parametrize("env, match", [
    ({"HYDRAMEDA_BRIDGE_PORT": "80"}, "out of range"),
    ({"HYDRAMEDA_BRIDGE_PORT": "abc"}, "integer"),
    ({"HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS": "0.0.0.0/0"}, "private"),
    ({"HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS": "8.8.8.0/24"}, "private"),
    ({"HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS": "nonsense"}, "invalid CIDR"),
])
def test_invalid_port_and_client_settings_refused(env: dict, match: str) -> None:
    with pytest.raises(hb.BridgeConfigError, match=match):
        hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": "172.17.0.1", "HYDRAMEDA_BRIDGE_TOKEN": TOKEN, **env})


def test_main_refuses_to_start_on_unsafe_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYDRAMEDA_BRIDGE_BIND", "0.0.0.0")
    started = []
    monkeypatch.setattr(hb, "BridgeHTTPServer", lambda *a, **k: started.append(a))
    assert hb.main() == 2 and started == []


# --------------------------------------------------------------------------- Host / client checks
LOOP = hb.BridgeConfig(bind="127.0.0.1", port=5679, allowed_hosts=hb.LOOPBACK_HOSTS, allowed_clients=())


@pytest.mark.parametrize("header, ok", [
    ("127.0.0.1:5679", True), ("localhost:5679", True), ("LOCALHOST", True), ("[::1]:5679", True),
    ("127.0.0.1:9999", False), ("evil.example:5679", False), ("evil.example", False),
    ("127.0.0.1:abc", False), ("", False), (None, False), ("127.0.0.1@evil.example", False),
    ("x" * 300, False),
])
def test_host_header_matrix(header: str | None, ok: bool) -> None:
    assert LOOP.host_ok(header) is ok


def test_gateway_host_and_clients() -> None:
    cfg = hb.load_bridge_config({"HYDRAMEDA_BRIDGE_BIND": "172.17.0.1", "HYDRAMEDA_BRIDGE_TOKEN": TOKEN})
    assert cfg.host_ok("host.docker.internal:5679") and cfg.host_ok("172.17.0.1:5679")
    assert not cfg.host_ok("localhost:5679")      # rebinding to loopback name is not accepted here
    assert cfg.client_ok("172.18.0.3") and cfg.client_ok("::ffff:172.18.0.3") and cfg.client_ok("127.0.0.1")
    assert not cfg.client_ok("10.0.0.5") and not cfg.client_ok("8.8.8.8") and not cfg.client_ok("garbage")


# --------------------------------------------------------------------------- live server
@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(hb, "execute_pipeline_job", lambda *a: calls.append(a))
    monkeypatch.setenv("HYDRAMEDA_BRIDGE_TOKEN", TOKEN)
    monkeypatch.setenv("HYDRAMEDA_ALLOWED_REPOS", str(tmp_path))
    servers = []

    def start(cfg: hb.BridgeConfig) -> int:
        srv = hb.BridgeHTTPServer(cfg, hb.BridgeHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv.server_address[1]

    yield start, calls
    for s in servers:
        s.shutdown()
        s.server_close()


def _req(port: int, method: str, path: str, host: str, body: dict | None = None) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host)
    data = json.dumps(body).encode() if body is not None else b""
    if body is not None:
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Hydrameda-Token", TOKEN)
        conn.putheader("Content-Length", str(len(data)))
    conn.endheaders(data if data else None)
    status = conn.getresponse().status
    conn.close()
    return status


def test_live_loopback_rejects_rebinding_host(serve) -> None:
    start, calls = serve
    port = start(hb.BridgeConfig(bind="127.0.0.1", port=None, allowed_hosts=hb.LOOPBACK_HOSTS, allowed_clients=()))
    assert _req(port, "GET", "/health", f"127.0.0.1:{port}") == 200
    assert _req(port, "GET", "/health", "attacker.example") == 421
    # Valid token + JSON but a foreign Host (DNS rebinding) is refused before anything runs
    assert _req(port, "POST", "/execute", "attacker.example", {"prompt": "x"}) == 421
    assert calls == []


def test_live_gateway_mode_host_rules(serve) -> None:
    start, _calls = serve
    gw = hb.BridgeConfig(bind="127.0.0.1", port=None,
                         allowed_hosts=frozenset({"172.17.0.1", "host.docker.internal"}),
                         allowed_clients=(ipaddress.ip_network("172.16.0.0/12"),))
    port = start(gw)
    assert _req(port, "GET", "/health", f"host.docker.internal:{port}") == 200
    assert _req(port, "GET", "/health", f"localhost:{port}") == 421


def test_live_client_address_filter(serve) -> None:
    start, _ = serve

    class OnlyTenNet(hb.BridgeConfig):
        def client_ok(self, address: str) -> bool:  # pretend loopback is outside the allowlist
            return False

    port = start(OnlyTenNet(bind="127.0.0.1", port=None, allowed_hosts=hb.LOOPBACK_HOSTS, allowed_clients=()))
    assert _req(port, "GET", "/health", f"127.0.0.1:{port}") == 403


# --------------------------------------------------------------------------- systemd unit

_UNIT_DIR = Path(__file__).resolve().parent.parent / "deploy" / "systemd"


def _unit_settings() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in (_UNIT_DIR / "hydrameda-bridge.service").read_text().splitlines():
        if line and not line.startswith(("#", "[")) and "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(k, []).append(v)
    return out


def test_unit_settings_pass_the_bridge_config_check() -> None:
    env = dict(e.split("=", 1) for e in _unit_settings()["Environment"])
    env["HYDRAMEDA_BRIDGE_TOKEN"] = TOKEN
    cfg = hb.load_bridge_config(env)
    assert not cfg.is_loopback and cfg.bind == "172.17.0.1"
    assert [str(n) for n in cfg.allowed_clients] == ["172.18.0.0/16"]


def test_unit_reads_secrets_file_and_drops_webhook_token() -> None:
    s = _unit_settings()
    assert s["EnvironmentFile"] == ["%h/.config/hydrameda/secrets.env"]
    assert "HYDRAMEDA_TRIGGER_TOKEN" in s["UnsetEnvironment"][0].split()
    assert not any("TOKEN=" in e for e in s["Environment"]), "no token literal in the unit"
    assert s["RestartPreventExitStatus"] == ["2"] and s["Restart"] == ["on-failure"]


def test_bridge_exits_2_on_refused_config() -> None:
    proc = subprocess.run([sys.executable, str(Path(hb.__file__))], check=False, capture_output=True, text=True,
                          env={"HYDRAMEDA_BRIDGE_BIND": "0.0.0.0", "PATH": "/usr/bin:/bin"}, timeout=60)
    assert proc.returncode == 2 and "refusing to start" in proc.stderr


@pytest.mark.parametrize("addr, deadline, rc", [("0.0.0.0", "1", 2), ("::", "1", 2),
                                                ("10.255.255.254", "1", 1), ("127.0.0.1", "1", 0)])
def test_wait_for_gateway_script(addr: str, deadline: str, rc: int) -> None:
    proc = subprocess.run([str(_UNIT_DIR / "wait-for-docker-gateway.sh"), addr, deadline],
                          check=False, capture_output=True, text=True, timeout=30)
    assert proc.returncode == rc, proc.stderr
