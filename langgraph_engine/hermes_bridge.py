#!/usr/bin/env python3
"""Hermes/n8n webhook bridge (Stage 5): dispatches Hydrameda builds and voice status reports.

Security model (fail closed):
- Every request except GET /health must carry `X-Hydrameda-Token` equal to HYDRAMEDA_BRIDGE_TOKEN.
  If HYDRAMEDA_BRIDGE_TOKEN is unset, protected endpoints answer 503 instead of running anything.
- POST bodies must be `application/json` (blocks browser "simple" cross-origin POSTs) and are size-bounded.
- `repo_path` must resolve inside HYDRAMEDA_ALLOWED_REPOS (os.pathsep-separated); default: HYDRAMEDA_ROOT.
- Builds always run with --non-interactive and never auto-approve.
- Listens on 127.0.0.1:5679 by default. HYDRAMEDA_BRIDGE_BIND opts in to one specific private
  address (e.g. the Docker gateway, so the n8n container can reach it). Unspecified addresses
  (0.0.0.0, ::), hostnames and public addresses are refused, and a non-loopback bind refuses to
  start without a HYDRAMEDA_BRIDGE_TOKEN of at least 32 characters.
- Every request (including /health) must carry an allowed Host header (DNS-rebinding defense)
  and come from an allowed client address (HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS CIDRs).
"""
import asyncio
import hmac
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HYDRAMEDA_ROOT = Path(os.getenv("HYDRAMEDA_ROOT", Path.home() / 'hydrameda'))
PYTHON_BIN = HYDRAMEDA_ROOT / '.venv' / 'bin' / 'python'
GRAPH_SCRIPT = HYDRAMEDA_ROOT / 'langgraph_engine' / 'graph.py'
HERMES_OUTBOX = Path.home() / '.hermes' / 'voice_outbox'
HERMES_OUTBOX.mkdir(parents=True, exist_ok=True)
MAX_BODY_BYTES = 64 * 1024
MAX_PROMPT_CHARS = 8000
TOKEN_HEADER = 'X-Hydrameda-Token'


def _allowed_repos() -> list[Path]:
    raw = os.getenv('HYDRAMEDA_ALLOWED_REPOS', '').strip()
    roots = [Path(e).expanduser().resolve() for e in raw.split(os.pathsep) if e.strip()]
    return roots or [HYDRAMEDA_ROOT.resolve()]


def resolve_allowed_repo(repo_path: str) -> Path:
    """Returns the resolved repo path if it is an existing git repo inside an allowed root, else raises ValueError."""
    resolved = Path(repo_path).expanduser().resolve()
    if not any(resolved == r or resolved.is_relative_to(r) for r in _allowed_repos()):
        raise ValueError(f'repo_path outside HYDRAMEDA_ALLOWED_REPOS: {resolved}')
    if not (resolved / '.git').exists():
        raise ValueError(f'repo_path is not an existing git repository: {resolved}')
    return resolved


def check_token(supplied: str | None) -> int:
    """Returns 0 if authorized, otherwise the HTTP status to send (503 unconfigured, 401 bad token)."""
    expected = os.getenv('HYDRAMEDA_BRIDGE_TOKEN', '')
    if not expected:
        return 503
    if not supplied or not hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8')):
        return 401
    return 0


DEFAULT_BIND = '127.0.0.1'
DEFAULT_PORT = 5679
MIN_NON_LOOPBACK_TOKEN_CHARS = 32
LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
CONTAINER_HOST_ALIAS = 'host.docker.internal'
DEFAULT_GATEWAY_CLIENTS = ('172.16.0.0/12',)   # Docker's default bridge address pool


class BridgeConfigError(ValueError):
    """Raised when the bridge network configuration is unsafe; the bridge refuses to start."""


@dataclass(frozen=True)
class BridgeConfig:
    bind: str
    port: int | None
    allowed_hosts: frozenset[str]
    allowed_clients: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]

    @property
    def is_loopback(self) -> bool:
        return ipaddress.ip_address(self.bind).is_loopback

    def host_ok(self, header: str | None) -> bool:
        """Host header must name an allowed host and, if a port is given, the bridge's port."""
        if not header or len(header) > 255:
            return False
        try:
            parts = urlsplit('//' + header.strip())
            host, port = parts.hostname, parts.port
        except ValueError:
            return False
        if host is None or host.lower() not in self.allowed_hosts:
            return False
        return port is None or self.port is None or port == self.port

    def client_ok(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address.split('%', 1)[0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_loopback or any(ip in net for net in self.allowed_clients)


LOOPBACK_CONFIG = BridgeConfig(bind=DEFAULT_BIND, port=None, allowed_hosts=LOOPBACK_HOSTS, allowed_clients=())


def load_bridge_config(env: dict[str, str] | None = None) -> BridgeConfig:
    """Builds the listen configuration from the environment, refusing unsafe settings."""
    env = dict(os.environ if env is None else env)
    raw_bind = (env.get('HYDRAMEDA_BRIDGE_BIND') or DEFAULT_BIND).strip()
    try:
        ip = ipaddress.ip_address(raw_bind.strip('[]'))
    except ValueError:
        raise BridgeConfigError(f"HYDRAMEDA_BRIDGE_BIND must be an IP literal, got {raw_bind!r}") from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        raise BridgeConfigError(f"refusing to listen on all interfaces ({raw_bind}); bind a specific address")
    if ip.is_multicast or ip.is_link_local or ip.is_reserved:
        raise BridgeConfigError(f"refusing to bind {ip}: multicast/link-local/reserved address")
    if not ip.is_loopback and not ip.is_private:
        raise BridgeConfigError(f"refusing to bind public address {ip}; use loopback or a private Docker gateway")
    try:
        port = int(env.get('HYDRAMEDA_BRIDGE_PORT') or DEFAULT_PORT)
    except ValueError:
        raise BridgeConfigError("HYDRAMEDA_BRIDGE_PORT must be an integer") from None
    if not 1024 <= port <= 65535:
        raise BridgeConfigError(f"HYDRAMEDA_BRIDGE_PORT out of range: {port}")
    token = env.get('HYDRAMEDA_BRIDGE_TOKEN', '')
    if not ip.is_loopback and len(token) < MIN_NON_LOOPBACK_TOKEN_CHARS:
        raise BridgeConfigError(
            f"refusing to listen on non-loopback {ip} without HYDRAMEDA_BRIDGE_TOKEN "
            f"(>= {MIN_NON_LOOPBACK_TOKEN_CHARS} chars)"
        )
    hosts = set(LOOPBACK_HOSTS) if ip.is_loopback else {str(ip), CONTAINER_HOST_ALIAS}
    for extra in (env.get('HYDRAMEDA_BRIDGE_ALLOWED_HOSTS') or '').split(','):
        if extra.strip():
            hosts.add(extra.strip().lower())
    raw_clients = env.get('HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS')
    cidrs: tuple[str, ...]
    if raw_clients is None:
        cidrs = () if ip.is_loopback else DEFAULT_GATEWAY_CLIENTS
    else:
        cidrs = tuple(c.strip() for c in raw_clients.split(',') if c.strip())
    nets = []
    for c in cidrs:
        try:
            net = ipaddress.ip_network(c, strict=False)
        except ValueError:
            raise BridgeConfigError(f"invalid CIDR in HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS: {c!r}") from None
        if net.prefixlen == 0 or not (net.is_private or net.is_loopback):
            raise BridgeConfigError(f"HYDRAMEDA_BRIDGE_ALLOWED_CLIENTS must be private networks, got {c!r}")
        nets.append(net)
    return BridgeConfig(bind=str(ip), port=port, allowed_hosts=frozenset(h.lower() for h in hosts),
                        allowed_clients=tuple(nets))


class BridgeHTTPServer(HTTPServer):
    """HTTPServer carrying a BridgeConfig; picks the address family from the bind address."""

    def __init__(self, config: BridgeConfig, handler: type[BaseHTTPRequestHandler]):
        self.bridge_config = config
        self.address_family = socket.AF_INET6 if ':' in config.bind else socket.AF_INET
        # port=None -> ephemeral (tests); main() always passes the configured port
        super().__init__((config.bind, config.port if config.port is not None else 0), handler)


async def _synthesize_edge_tts(text: str, out_file: Path):
    import edge_tts
    comm = edge_tts.Communicate(text, voice='en-GB-RyanNeural', rate='+5%')
    await comm.save(str(out_file))

def execute_pipeline_job(sender: str, prompt: str, repo_path: str):
    slug = re.sub(r'[^a-z0-9]+', '-', prompt.lower()).strip('-')[:24].rstrip('-')
    task_id = f"hermes-{slug or 'task'}-{int(time.time())}"
    cmd = [str(PYTHON_BIN), str(GRAPH_SCRIPT), f'--prompt={prompt}', f'--repo={repo_path}', '--task-id', task_id, '--non-interactive']
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    print(proc.stdout, flush=True)
    if proc.returncode == 0 and 'status: PASSED' in proc.stdout:
        status = 'PASSED'
    elif 'paused in AWAITING_APPROVAL' in proc.stdout:
        status = 'AWAITING_APPROVAL'
    else:
        status = 'FAILED'
    summary_speech = f'Hydrameda build report for {slug.replace("-", " ")}. Task is {status.replace("_", " ").lower()}.'
    mp3_path = HERMES_OUTBOX / f'{task_id}.mp3'
    try:
        asyncio.run(_synthesize_edge_tts(summary_speech, mp3_path))
    except Exception as e:  # noqa: BLE001 - optional audio synthesis failure should not fail pipeline job
        print(f'Edge-TTS warning: {e}', flush=True)
    manifest_path = HERMES_OUTBOX / f'{task_id}.json'
    manifest_path.write_text(json.dumps({
        'task_id': task_id, 'sender': sender, 'status': status,
        'text_summary': summary_speech, 'audio_file': str(mp3_path),
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S')
    }, indent=2))
    print(f'🔊 [Stage 5 Complete] {task_id} -> {status} | Audio: {mp3_path}', flush=True)

class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args): pass
    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def _network_ok(self) -> bool:
        cfg: BridgeConfig = getattr(self.server, 'bridge_config', LOOPBACK_CONFIG)
        if not cfg.client_ok(str(self.client_address[0])):
            self._send_json(403, {'error': 'client address not allowed'})
            return False
        if not cfg.host_ok(self.headers.get('Host')):
            self._send_json(421, {'error': 'Host header not allowed'})
            return False
        return True
    def _authorized(self) -> bool:
        code = check_token(self.headers.get(TOKEN_HEADER))
        if code == 0:
            return True
        msg = 'bridge token not configured (set HYDRAMEDA_BRIDGE_TOKEN)' if code == 503 else 'unauthorized'
        self._send_json(code, {'error': msg})
        return False
    def do_GET(self):
        if not self._network_ok():
            return
        if self.path == '/health':
            self._send_json(200, {'status': 'ok', 'service': 'hydrameda-hermes-bridge', 'port': 5679})
        elif not self._authorized():
            return
        elif self.path == '/outbox':
            items = sorted([p.name for p in HERMES_OUTBOX.glob('*.mp3')])
            self._send_json(200, {'voice_notes': items, 'outbox_dir': str(HERMES_OUTBOX)})
        else:
            self._send_json(404, {'error': 'not found'})
    def do_POST(self):
        if not self._network_ok():
            return
        if self.path in ('/webhook/hydrameda-trigger', '/execute'):
            if not self._authorized():
                return
            ctype = (self.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            if ctype != 'application/json':
                self._send_json(415, {'error': 'Content-Type must be application/json'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY_BYTES:
                self._send_json(413 if length > MAX_BODY_BYTES else 400, {'error': 'invalid Content-Length'})
                return
            try:
                data = json.loads(self.rfile.read(length).decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {'error': 'invalid JSON body'})
                return
            if not isinstance(data, dict):
                self._send_json(400, {'error': 'JSON body must be an object'})
                return
            sender = str(data.get('sender') or 'hermes')[:64]
            prompt = data.get('prompt')
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
                self._send_json(400, {'error': f'prompt must be a non-empty string <= {MAX_PROMPT_CHARS} chars'})
                return
            try:
                repo_path = str(resolve_allowed_repo(str(data.get('repo_path') or HYDRAMEDA_ROOT)))
            except ValueError as e:
                self._send_json(403, {'error': str(e)})
                return
            threading.Thread(target=execute_pipeline_job, args=(sender, prompt, repo_path), daemon=True).start()
            self._send_json(202, {'accepted': True, 'sender': sender, 'outbox': str(HERMES_OUTBOX)})
        else:
            self._send_json(404, {'error': 'not found'})

def main() -> int:
    try:
        config = load_bridge_config()
    except BridgeConfigError as e:
        print(f"hermes_bridge: refusing to start: {e}", file=sys.stderr, flush=True)
        return 2
    server = BridgeHTTPServer(config, BridgeHandler)
    print(f"hermes_bridge listening on {config.bind}:{config.port} "
          f"(hosts={sorted(config.allowed_hosts)}, clients={[str(n) for n in config.allowed_clients] or ['loopback']})",
          flush=True)
    server.serve_forever()
    return 0


if __name__ == '__main__':
    sys.exit(main())
