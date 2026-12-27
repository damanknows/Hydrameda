"""Benchmark-harness model metering: one pinned model, a hard spending cap, full call records.

Harness-only. Nothing here is imported by the product; the per-task driver installs
`MeteredCompletion` in place of `litellm.completion` inside its own process.

Spending cap: before every call the worst-case cost of that call (conservative input-token
estimate x input price + max_tokens x output price) is reserved against a ledger shared by all
tasks of a run. If the reservation does not fit under the cap, the call is refused with
`BudgetExceeded` and never sent. After the call the reservation is replaced by the actual cost
from the provider's reported usage; if usage is missing, or the call failed in a way that may
still have been billed (timeout, connection drop), the worst case stays charged.

Prices are per 1M tokens and must be copied from the provider's official model page
(source URL and check date are recorded next to each entry and in every result file).
"""
from __future__ import annotations

import fcntl
import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Price:
    model: str            # exact litellm model string the run is pinned to
    input_per_m: float    # USD per 1M input tokens
    output_per_m: float   # USD per 1M output tokens
    max_context: int      # provider max context for the account tier in use
    source_url: str
    checked: str          # date the official page was read
    local: bool = False   # local Ollama model: $0, only the loopback endpoint below is allowed
    api_base: str | None = None


# The only endpoints a local-model run may reach. A local run never carries a cloud key and never
# falls back to a cloud model; see MeteredCompletion and docs/EXPERIMENT_PROTOCOL.md section 13.
LOCAL_ENDPOINTS = ("http://127.0.0.1:11434", "http://localhost:11434")
LOCAL_MAX_CONTEXT = 32_768  # qwen2.5-coder-3b was trained for 32K; anything larger is refused


def is_local_endpoint(url: str | None) -> bool:
    if not url:
        return False
    u = urlsplit(url.rstrip("/"))
    return f"{u.scheme}://{u.hostname}:{u.port}" in LOCAL_ENDPOINTS and u.path in ("", "/")


# Official model pages, read 2026-12-26 (see docs/EXPERIMENT_PROTOCOL.md).
PRICES: dict[str, Price] = {
    "cerebras/gpt-oss-120b": Price(
        "cerebras/gpt-oss-120b", 0.35, 0.75, 65_000,
        "https://inference-docs.cerebras.ai/models/openai-oss", "2026-12-26"),
    "groq/openai/gpt-oss-120b": Price(
        "groq/openai/gpt-oss-120b", 0.33, 0.71, 131_072,
        "https://console.groq.com/docs/model/openai/gpt-oss-120b", "2026-12-26"),
    # Local Ollama tag created from plan section 8 (num_ctx 32768). No charge.
    "ollama_chat/qwen2.5-coder-3b-32k": Price(
        "ollama_chat/qwen2.5-coder-3b-32k", 0.0, 0.0, LOCAL_MAX_CONTEXT,
        "local Ollama, no charge", "2026-12-27", local=True, api_base="http://127.0.0.1:11434"),
}

# A token is never shorter than ~1 byte of UTF-8 for these tokenizers; counting every byte as a
# token over-estimates input by ~3-4x, which is the safe direction for a spending cap.
def worst_case_input_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(len(str(m.get("content", "")).encode("utf-8")) + 16 for m in messages) + 64


def call_cost(price: Price, prompt_tokens: int, completion_tokens: int) -> float:
    return prompt_tokens * price.input_per_m / 1e6 + completion_tokens * price.output_per_m / 1e6


class BudgetExceeded(RuntimeError):
    """Raised before sending a call whose worst-case cost would break the cap."""


class PinViolation(BudgetExceeded):
    """A call asked for another model or endpoint than the pinned one; refused, never sent."""


class Ledger:
    """File-backed, flock-protected spend ledger shared by every task process of one run."""

    def __init__(self, path: Path, cap_usd: float):
        if not (cap_usd > 0 and math.isfinite(cap_usd)):
            raise ValueError("spending cap must be a positive finite number")
        self.path = Path(path)
        self.cap_usd = cap_usd
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(json.dumps({"cap_usd": cap_usd, "spent_usd": 0.0, "reserved_usd": 0.0,
                                             "calls": 0, "refused": 0}))

    def _update(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with open(self.path, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            data = json.loads(fh.read() or "{}")
            if float(data.get("cap_usd", self.cap_usd)) != self.cap_usd:
                raise ValueError("ledger cap differs from the configured cap; refusing to continue")
            out = fn(data)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(data))
            fh.flush()
            return out

    def reserve(self, amount: float) -> None:
        def f(d: dict[str, Any]) -> str | None:
            if d["spent_usd"] + d["reserved_usd"] + amount > self.cap_usd + 1e-12:
                d["refused"] += 1  # persisted: the refusal is raised after the ledger is written
                return (f"worst-case ${amount:.4f} would exceed cap ${self.cap_usd:.2f} "
                        f"(spent ${d['spent_usd']:.4f}, reserved ${d['reserved_usd']:.4f})")
            d["reserved_usd"] += amount
            return None
        refusal = self._update(f)
        if refusal:
            raise BudgetExceeded(refusal)

    def settle(self, reserved: float, actual: float) -> None:
        def f(d: dict[str, Any]) -> None:
            d["reserved_usd"] = max(0.0, d["reserved_usd"] - reserved)
            d["spent_usd"] += actual
            d["calls"] += 1
        self._update(f)

    def snapshot(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))


# Error kinds that are the provider's/infrastructure's fault, never the generated code's.
INFRA_KINDS = ("rate_limit", "timeout", "connection", "auth", "billing", "server_error",
               "context_length", "budget", "pin_violation", "provider_error")


def classify_error(exc: BaseException) -> str:
    if isinstance(exc, PinViolation):
        return "pin_violation"
    if isinstance(exc, BudgetExceeded):
        return "budget"
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if "ratelimit" in name or "429" in text or "rate limit" in text or "too many requests" in text:
        return "rate_limit"
    if "timeout" in name or "timed out" in text:
        return "timeout"
    if "connection" in name or "apiconnection" in name:
        return "connection"
    if "402" in text or "payment required" in text or "payment_required" in text:
        return "billing"  # refused before processing: no credit on the account
    if "authentication" in name or "401" in text or "permissiondenied" in name:
        return "auth"
    if "contextwindow" in name or "context length" in text or "context_length" in text:
        return "context_length"
    if "serviceunavailable" in name or "internalserver" in name or " 5" in text[:6]:
        return "server_error"
    return "provider_error"


# A failed call that may still have been processed (and billed) keeps its worst case charged.
_MAYBE_BILLED = ("timeout", "connection", "server_error", "provider_error")


@dataclass
class CallRecord:
    index: int
    started: float
    duration_s: float
    model: str
    max_tokens: int
    temperature: float | None
    messages: list[dict[str, Any]]
    response: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    reserved_usd: float
    cost_usd: float
    cost_basis: str          # "usage" | "worst_case" | "not_sent"
    error_kind: str | None
    error: str | None
    finish_reason: str | None = None
    timeout_s: float | None = None
    api_base: str | None = None
    output_truncated: bool = False         # the model stopped at max_tokens
    prompt_truncation_suspect: bool = False  # prompt (+ requested output) did not fit the context


class MeteredCompletion:
    """Drop-in replacement for `litellm.completion` that enforces the pin and the cap."""

    def __init__(self, transport: Callable[..., Any], price: Price, ledger: Ledger,
                 settings: dict[str, Any], log_path: Path):
        self.transport = transport
        self.price = price
        self.ledger = ledger
        self.settings = dict(settings)
        self.log_path = Path(log_path)
        self.records: list[CallRecord] = []
        if price.local and not is_local_endpoint(price.api_base):
            raise PinViolation(f"local model {price.model!r} must use a loopback Ollama endpoint, "
                               f"not {price.api_base!r}")

    def __call__(self, **kwargs: Any) -> Any:
        model = kwargs.get("model")
        if model != self.price.model:
            # Pin violation is a harness/config error: refuse rather than call another model.
            raise PinViolation(f"model {model!r} is not the pinned model {self.price.model!r}")
        if self.price.local:
            asked = kwargs.get("api_base") or kwargs.get("base_url")
            if asked and not is_local_endpoint(str(asked)):
                raise PinViolation(f"endpoint {asked!r} is not the local Ollama endpoint")
            kwargs.pop("base_url", None)
            kwargs.pop("api_key", None)  # a local run never carries a provider key
            kwargs["api_base"] = self.price.api_base
        if "seed" in self.settings:
            kwargs["seed"] = self.settings["seed"]
        for k in ("fallbacks", "context_window_fallbacks", "num_retries"):
            kwargs.pop(k, None)
        kwargs["num_retries"] = 0  # retries are decided by the run orchestrator, not hidden here
        if "temperature" in self.settings:
            kwargs["temperature"] = self.settings["temperature"]
        max_tokens = int(kwargs.get("max_tokens") or 0)
        if max_tokens <= 0:
            raise BudgetExceeded("refusing an unbounded call: max_tokens must be set")
        if "timeout" in self.settings:
            # Slow local inference: allow the requested output at a floor generation speed on
            # top of the base timeout, so a long reply is not mistaken for a hung endpoint.
            rate = float(self.settings.get("min_output_tokens_per_s") or 0)
            kwargs["timeout"] = float(self.settings["timeout"]) + (max_tokens / rate if rate > 0 else 0.0)
        messages = list(kwargs.get("messages") or [])
        in_worst = worst_case_input_tokens(messages)
        reserve = call_cost(self.price, in_worst, max_tokens)
        rec = CallRecord(index=len(self.records), started=time.time(), duration_s=0.0, model=model,
                         max_tokens=max_tokens, temperature=kwargs.get("temperature"),
                         messages=messages, response=None, prompt_tokens=None, completion_tokens=None,
                         reserved_usd=round(reserve, 6), cost_usd=0.0, cost_basis="not_sent",
                         error_kind=None, error=None, api_base=kwargs.get("api_base"),
                         timeout_s=kwargs.get("timeout"))
        # No tokenizer emits more than ~6 UTF-8 bytes per token for code/English, so this is a
        # lower bound on prompt tokens: if even it does not fit, the prompt will be cut.
        if in_worst // 6 + max_tokens > self.price.max_context:
            rec.prompt_truncation_suspect = True
        try:
            self.ledger.reserve(reserve)
        except BudgetExceeded as e:
            rec.error_kind, rec.error = "budget", str(e)
            self._log(rec)
            raise
        t0 = time.perf_counter()
        try:
            resp = self.transport(**kwargs)
        except Exception as e:
            rec.duration_s = time.perf_counter() - t0
            rec.error_kind = classify_error(e)
            rec.error = str(e)[:500]
            charged = reserve if rec.error_kind in _MAYBE_BILLED else 0.0
            rec.cost_usd, rec.cost_basis = round(charged, 6), ("worst_case" if charged else "not_billed")
            self.ledger.settle(reserve, charged)
            self._log(rec)
            raise
        rec.duration_s = time.perf_counter() - t0
        usage = getattr(resp, "usage", None)
        p = getattr(usage, "prompt_tokens", None) if usage is not None else None
        c = getattr(usage, "completion_tokens", None) if usage is not None else None
        if isinstance(p, int) and isinstance(c, int) and p >= 0 and c >= 0:
            actual, basis = call_cost(self.price, p, c), "usage"
        else:
            actual, basis = reserve, "worst_case"
        rec.prompt_tokens, rec.completion_tokens = p, c
        rec.cost_usd, rec.cost_basis = round(actual, 6), basis
        try:
            rec.response = resp.choices[0].message.content
        except (AttributeError, IndexError, TypeError):
            rec.response = None
        fr = getattr((getattr(resp, "choices", None) or [None])[0], "finish_reason", None)
        rec.finish_reason = fr if isinstance(fr, str) else None
        rec.output_truncated = rec.finish_reason == "length" or (isinstance(c, int) and c >= max_tokens)
        if isinstance(p, int) and p + max_tokens > self.price.max_context:
            rec.prompt_truncation_suspect = True  # Ollama silently drops the start of such prompts
        self.ledger.settle(reserve, actual)
        self._log(rec)
        return resp

    def _log(self, rec: CallRecord) -> None:
        self.records.append(rec)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(rec)) + "\n")

    def totals(self) -> dict[str, Any]:
        return {
            "calls": len(self.records),
            "prompt_tokens": sum(r.prompt_tokens or 0 for r in self.records),
            "completion_tokens": sum(r.completion_tokens or 0 for r in self.records),
            "cost_usd": round(sum(r.cost_usd for r in self.records), 6),
            "worst_case_charged_calls": sum(r.cost_basis == "worst_case" for r in self.records),
            "output_truncated_calls": sum(r.output_truncated for r in self.records),
            "prompt_truncation_suspect_calls": sum(r.prompt_truncation_suspect for r in self.records),
            "call_seconds": round(sum(r.duration_s for r in self.records), 2),
            "errors": [r.error_kind for r in self.records if r.error_kind],
        }
