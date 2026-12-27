"""In-sandbox launcher for the OpenCode adapter. Runs INSIDE bwrap. Stdlib only.

The sandbox has its own network namespace (no interfaces besides an isolated loopback). The
only way out is the unix socket at $HYD_MODEL_SOCK, behind which the host-side forwarder talks
to exactly one model endpoint. This launcher:

  * listens on 127.0.0.1:$HYD_LISTEN_PORT (the sandbox's own loopback) and relays each TCP
    connection to $HYD_MODEL_SOCK, so OpenCode can use a plain http:// baseURL;
  * mode `run`:   starts OpenCode (argv after `--`) and exits with its exit code;
  * mode `probe`: checks the isolation properties and the resolved OpenCode config, then prints
                  one line `HYD-PROBE <nonce> <json>`. The nonce arrives on stdin after this
                  process made itself non-dumpable, so the probed program cannot forge the line.
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import urllib.request

PR_SET_DUMPABLE = 4


def _relay(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _serve(port: int, sock_path: str) -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)

    def accept_loop() -> None:
        while True:
            try:
                client, _ = srv.accept()
            except OSError:
                return
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                upstream.connect(sock_path)
            except OSError:
                client.close()
                upstream.close()
                continue
            threading.Thread(target=_relay, args=(client, upstream), daemon=True).start()
            threading.Thread(target=_relay, args=(upstream, client), daemon=True).start()

    threading.Thread(target=accept_loop, daemon=True).start()
    return srv


def _connect_ok(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _probe(cmd: list[str], port: int) -> dict:
    forbidden_targets = json.loads(os.environ.get("HYD_FORBIDDEN_TARGETS", "[]"))
    forbidden_paths = json.loads(os.environ.get("HYD_FORBIDDEN_PATHS", "[]"))
    cfg_path = os.environ.get("OPENCODE_CONFIG", "")
    try:
        ifaces = sorted(os.listdir("/sys/class/net"))
    except OSError:
        ifaces = []
    with open("/proc/net/dev", encoding="utf-8") as f:
        proc_ifaces = sorted(line.split(":", 1)[0].strip() for line in f.readlines()[2:])
    reachable = [f"{h}:{p}" for h, p in forbidden_targets if _connect_ok(h, int(p))]
    visible = [p for p in forbidden_paths if os.path.exists(p)]
    cfg_writable = os.access(cfg_path, os.W_OK)
    try:
        with open(cfg_path, "a", encoding="utf-8"):
            cfg_writable = True
    except OSError:
        pass
    forwarder: dict[str, object] = {"ok": False, "status": None}
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=10) as r:
            forwarder = {"ok": r.status == 200, "status": r.status}
    except Exception as e:  # noqa: BLE001 - report any failure as not reachable
        forwarder = {"ok": False, "status": type(e).__name__}
    try:
        dc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        debug = {"rc": dc.returncode, "stdout": dc.stdout[-200_000:]}
    except (OSError, subprocess.SubprocessError) as e:
        debug = {"rc": None, "stdout": "", "error": type(e).__name__}
    return {
        "net_interfaces": proc_ifaces or ifaces,
        "forbidden_reachable": reachable,
        "forbidden_paths_visible": visible,
        "config_writable": cfg_writable,
        "forwarder": forwarder,
        "debug_config": debug,
        "env_keys": sorted(os.environ),
    }


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[2] != "--":
        print("usage: launcher.py run|probe -- <cmd...>", file=sys.stderr)
        return 64
    mode, cmd = sys.argv[1], sys.argv[3:]
    port = int(os.environ["HYD_LISTEN_PORT"])
    sock_path = os.environ["HYD_MODEL_SOCK"]
    _serve(port, sock_path)
    if mode == "probe":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            print("HYD-PROBE-FATAL prctl", flush=True)
            return 3
        nonce = sys.stdin.readline().strip()
        result = _probe(cmd, port)
        sys.stdout.write(f"HYD-PROBE {nonce} {json.dumps(result, sort_keys=True)}\n")
        sys.stdout.flush()
        return 0
    if mode == "run":
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, check=False)
        return proc.returncode
    return 64


if __name__ == "__main__":
    sys.exit(main())
