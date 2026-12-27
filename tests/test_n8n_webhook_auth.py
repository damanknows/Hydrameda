"""n8n webhook header authentication and the hydrameda-voice trigger script.

The n8n workflow must authenticate both hops through n8n *credentials* (stored in n8n's
encrypted credential store), never through literal header values or $env expressions in the
exported JSON. The voice script must send the token as a header, prefer HYDRAMEDA_TRIGGER_TOKEN
(n8n webhook) over HYDRAMEDA_BRIDGE_TOKEN (bridge), refuse to run without one, and build its
JSON body with a real encoder.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "n8n_hydrameda_workflow.json"
VOICE = ROOT / "scripts" / "hydrameda-voice"


def _nodes() -> dict[str, dict]:
    return {n["id"]: n for n in json.loads(WORKFLOW.read_text(encoding="utf-8"))["nodes"]}


def test_incoming_webhook_requires_header_auth_credential() -> None:
    hook = _nodes()["webhook-node"]
    assert hook["type"] == "n8n-nodes-base.webhook"
    assert hook["parameters"]["authentication"] == "headerAuth"
    cred = hook["credentials"]["httpHeaderAuth"]
    assert cred["name"] == "Hydrameda Webhook Header Auth"


def test_bridge_call_uses_credential_not_env_or_literal() -> None:
    bridge = _nodes()["bridge-node"]
    params = bridge["parameters"]
    assert params["authentication"] == "genericCredentialType"
    assert params["genericAuthType"] == "httpHeaderAuth"
    assert bridge["credentials"]["httpHeaderAuth"]["name"] == "Hydrameda Bridge Token"
    assert "headerParameters" not in params, "tokens must come from the credential store"


def test_bridge_url_reaches_host_from_container() -> None:
    """Inside the n8n container 127.0.0.1 is the container itself; the host is host.docker.internal
    (docker-compose extra_hosts: host-gateway). The bridge must opt in to that gateway address."""
    url = _nodes()["bridge-node"]["parameters"]["url"]
    assert url == "http://host.docker.internal:5679/webhook/hydrameda-trigger"


def test_workflow_export_contains_no_secret_material() -> None:
    raw = WORKFLOW.read_text(encoding="utf-8")
    assert "$env" not in raw
    assert not re.search(r"X-Hydrameda-Token\"\s*,\s*\"value\"", raw)
    for pattern in (r"sk-[A-Za-z0-9_-]{16,}", r"[0-9a-f]{32,}", r"gsk_[A-Za-z0-9]{16,}"):
        assert not re.search(pattern, raw), pattern


# ---------------------------------------------------------------------------
# hydrameda-voice
# ---------------------------------------------------------------------------
@pytest.fixture
def capture_server():
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a: object) -> None:
            pass

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            received.append({"headers": dict(self.headers), "body": body.decode("utf-8")})
            payload = b'{"accepted": true}'
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/webhook/hydrameda-trigger", received
    server.shutdown()
    server.server_close()


def _run_voice(url: str, prompt: str, **env_overrides: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("HYDRAMEDA_TRIGGER_TOKEN", "HYDRAMEDA_BRIDGE_TOKEN")}
    env.update({"HERMES_GATEWAY_URL": url, **env_overrides})
    return subprocess.run(["bash", str(VOICE), prompt, "tester"], env=env,
                          capture_output=True, text=True, timeout=30, check=False)


def test_voice_refuses_without_token(capture_server) -> None:
    url, received = capture_server
    res = _run_voice(url, "build x")
    assert res.returncode == 1
    assert "HYDRAMEDA_TRIGGER_TOKEN" in res.stderr
    assert received == []


def test_voice_sends_trigger_token_with_precedence(capture_server) -> None:
    url, received = capture_server
    res = _run_voice(url, "build x", HYDRAMEDA_TRIGGER_TOKEN="n8n-tok", HYDRAMEDA_BRIDGE_TOKEN="bridge-tok")
    assert res.returncode == 0, res.stderr
    assert received[0]["headers"]["X-Hydrameda-Token"] == "n8n-tok"
    assert "n8n-tok" not in res.stdout + res.stderr


def test_voice_falls_back_to_bridge_token(capture_server) -> None:
    url, received = capture_server
    res = _run_voice(url, "build x", HYDRAMEDA_BRIDGE_TOKEN="bridge-tok")
    assert res.returncode == 0, res.stderr
    assert received[0]["headers"]["X-Hydrameda-Token"] == "bridge-tok"


def test_voice_json_body_resists_injection(capture_server) -> None:
    url, received = capture_server
    evil = 'x", "repo_path": "/etc", "z": "'
    res = _run_voice(url, evil, HYDRAMEDA_BRIDGE_TOKEN="bridge-tok")
    assert res.returncode == 0, res.stderr
    body = json.loads(received[0]["body"])
    assert body["prompt"] == evil
    assert body["repo_path"] == str(ROOT)
    assert received[0]["headers"]["Content-Type"] == "application/json"


def test_voice_rejects_token_with_header_breaking_chars(capture_server) -> None:
    url, received = capture_server
    res = _run_voice(url, "build x", HYDRAMEDA_BRIDGE_TOKEN='a"b')
    assert res.returncode == 1
    assert received == []
