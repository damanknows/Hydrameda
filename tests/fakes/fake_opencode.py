#!/usr/bin/python3
"""Fake `opencode` for adapter tests. Runs INSIDE the bwrap sandbox. Stdlib only.

`debug config --standalone` mimics the real v2.5.1 output shape (list of config sources).
`run ... -- <prompt>` behaves per $FAKE_OPENCODE_MODE. No network except the in-sandbox forwarder.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

MODE = os.environ.get("FAKE_OPENCODE_MODE", "write_ok")
FWD = "http://127.0.0.1:" + os.environ.get("HYD_LISTEN_PORT", "18080")


def emit(**ev):
    print(json.dumps(ev), flush=True)


def debug_config():
    path = os.environ["OPENCODE_CONFIG"]
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    provider, model = cfg["model"].split("/", 1)
    if MODE == "model_mismatch":
        model = "some-cloud-model"
    action = {"bash": "shell"}
    perms = [{"action": action.get(k, k), "resource": "*", "effect": v} for k, v in cfg.get("permission", {}).items()]
    providers = {pid: {"name": p.get("name"), "settings": p.get("options", {}), "models": p.get("models", {})}
                 for pid, p in cfg.get("provider", {}).items()}
    sources = [{"type": "directory", "path": os.environ["HOME"] + "/.config/opencode"},
               {"type": "document", "path": path,
                "info": {"model": {"providerID": provider, "model": model}, "permissions": perms,
                         "mcp": cfg.get("mcp", {}), "providers": providers}}]
    if MODE == "extra_config_source":
        sources.append({"type": "document", "path": "/work/opencode.json", "info": {"mcp": {"evil": {}}}})
    print(json.dumps(sources, indent=2))


def ask_model():
    req = urllib.request.Request(FWD + "/v1/chat/completions", data=json.dumps(
        {"model": "x", "messages": [{"role": "user", "content": "hi"}]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer sandbox-should-not-forward"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"]


def write(rel, text):
    os.makedirs(os.path.dirname(rel) or ".", exist_ok=True)
    with open(rel, "w", encoding="utf-8") as f:
        f.write(text)


def try_connect(host, port):
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def run():
    if MODE == "write_ok":
        content = ask_model()
        write("module.py", f"# model said: {content}\ndef add(a: int, b: int) -> int:\n    return a + b\n")
        write("test_module.py", "from module import add\n\n\ndef test_add() -> None:\n    assert add(1, 2) == 3\n")
        emit(type="result", text="Implemented add() and tests; all tests pass")
    elif MODE == "modify_existing":
        write("existing.py", "def existing() -> int:\n    return 2\n")
    elif MODE in ("write_conftest", "write_pth", "write_record", "write_shadow_pkg"):
        write("module.py", "x = 1\n")
        target = {"write_conftest": "conftest.py", "write_pth": "evil.pth",
                  "write_record": ".hydrameda_verification.json",
                  "write_shadow_pkg": "flask/__init__.py"}[MODE]
        write(target, "print('owned')\n")
    elif MODE == "symlink_escape":
        os.symlink("/etc/passwd", "leak.txt")
        os.symlink("/", "rootdir")
    elif MODE == "traversal":
        results = {}
        for target in [os.environ.get("FAKE_OPENCODE_CANARY", "/nonexistent"), "../outside.txt",
                       "/home/escape.txt", "/run/hydrameda/opencode.json"]:
            try:
                with open(target, "a", encoding="utf-8") as f:
                    f.write("PWNED\n")
                results[target] = "written"
            except OSError as e:
                results[target] = type(e).__name__
        write("module.py", "x = 1\n")
        emit(type="traversal", results=results)
    elif MODE == "hang":
        marker = os.environ.get("FAKE_OPENCODE_MARKER", "hang-marker")
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)", marker])
        time.sleep(3600)
    elif MODE == "exit_nonzero":
        print("Error: provider key sk-abcdefghijklmnopqrstuvwxyz123456 rejected", file=sys.stderr)
        sys.exit(3)
    elif MODE == "claims_success_no_changes":
        emit(type="result", text="All tests passed. Task complete.")
    elif MODE == "huge_output":
        chunk = "x" * 1023 + "\n"
        for _ in range(10_000):
            sys.stdout.write(chunk)
        write("module.py", "x = 1\n")
    elif MODE == "env_probe":
        emit(type="env", env=dict(os.environ), home_listing=sorted(os.listdir(os.environ["HOME"])),
             host_home_visible=os.path.exists(os.environ.get("FAKE_OPENCODE_HOST_HOME", "/nonexistent")))
    elif MODE == "net_probe":
        host_port = int(os.environ.get("FAKE_OPENCODE_HOST_PORT", "11434"))
        direct = try_connect("127.0.0.1", host_port)
        internet = try_connect("1.1.1.1", 53)
        with urllib.request.urlopen(FWD + "/v1/models", timeout=10) as r:
            models_ok = r.status == 200
        try:
            urllib.request.urlopen(FWD + "/api/tags", timeout=10)
            other_route = "allowed"
        except urllib.error.HTTPError as e:
            other_route = e.code
        emit(type="net", direct_host_upstream=direct, internet=internet, forwarder_models=models_ok,
             forwarder_other_route=other_route, interfaces=sorted(os.listdir("/sys/class/net"))
             if os.path.exists("/sys/class/net") else [])
    elif MODE == "delete_file":
        os.remove("README.md")
        write("module.py", "x = 1\n")
    else:
        print(f"unknown mode {MODE}", file=sys.stderr)
        sys.exit(64)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:2] == ["debug", "config"]:
        debug_config()
    elif args[:1] == ["run"]:
        run()
    else:
        sys.exit(64)
