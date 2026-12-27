"""Minimal Ollama /api/chat client, loopback only (protocol section 2)."""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Any
from urllib.parse import urlsplit

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def check_loopback(base: str) -> str:
    u = urlsplit(base)
    if u.scheme != "http" or u.hostname not in LOOPBACK or u.path not in ("", "/"):
        raise ValueError(f"refusing non-loopback Ollama endpoint {base!r}")
    return base.rstrip("/")


class Ollama:
    def __init__(self, base: str, model: str, timeout_s: float = 1800.0):
        self.base = check_loopback(base)
        self.model = model
        self.timeout_s = timeout_s

    def _post(self, path: str, body: dict[str, Any], timeout: float) -> Any:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # loopback only, checked above
            return json.load(r)

    def chat(self, prompt: str, options: dict[str, Any]) -> dict[str, Any]:
        t0 = time.time()
        r = self._post("/api/chat", {"model": self.model, "stream": False, "options": options,
                                     "messages": [{"role": "user", "content": prompt}]}, self.timeout_s)
        return {"reply": (r.get("message") or {}).get("content", ""), "done_reason": r.get("done_reason"),
                "prompt_tokens": r.get("prompt_eval_count"), "output_tokens": r.get("eval_count"),
                "eval_s": (r.get("eval_duration") or 0) / 1e9, "prompt_eval_s": (r.get("prompt_eval_duration") or 0) / 1e9,
                "load_s": (r.get("load_duration") or 0) / 1e9, "wall_s": round(time.time() - t0, 3),
                "model_reported": r.get("model")}

    def info(self) -> dict[str, Any]:
        with urllib.request.urlopen(self.base + "/api/tags", timeout=20) as r:
            tags = {m["name"]: m for m in json.load(r).get("models", [])}
        tag = tags.get(self.model) or tags.get(self.model + ":latest")
        if tag is None:
            raise SystemExit(f"model {self.model!r} is not installed")
        show = self._post("/api/show", {"model": self.model}, 20)
        with urllib.request.urlopen(self.base + "/api/version", timeout=20) as r:
            ver = json.load(r).get("version")
        return {"tag": tag["name"], "digest": tag.get("digest"), "size_bytes": tag.get("size"),
                "details": show.get("details"), "parameters": show.get("parameters"),
                "ollama_version": ver, "base": self.base}
