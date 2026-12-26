#!/usr/bin/env python3
"""Hermes/n8n webhook bridge (Stage 5): dispatches Hydrameda builds and voice status reports.

Security model (fail closed):
- Every request except GET /health must carry `X-Hydrameda-Token` equal to HYDRAMEDA_BRIDGE_TOKEN.
  If HYDRAMEDA_BRIDGE_TOKEN is unset, protected endpoints answer 503 instead of running anything.
- POST bodies must be `application/json` (blocks browser "simple" cross-origin POSTs) and are size-bounded.
- `repo_path` must resolve inside HYDRAMEDA_ALLOWED_REPOS (os.pathsep-separated); default: HYDRAMEDA_ROOT.
- Builds always run with --non-interactive and never auto-approve.
"""
import asyncio
import hmac
import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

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
    def _authorized(self) -> bool:
        code = check_token(self.headers.get(TOKEN_HEADER))
        if code == 0:
            return True
        msg = 'bridge token not configured (set HYDRAMEDA_BRIDGE_TOKEN)' if code == 503 else 'unauthorized'
        self._send_json(code, {'error': msg})
        return False
    def do_GET(self):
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

if __name__ == '__main__':
    HTTPServer(('127.0.0.1', 5679), BridgeHandler).serve_forever()
