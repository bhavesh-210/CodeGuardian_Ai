"""LLM client: free tiers only.

Providers (all speak the OpenAI chat API, so switching is only a base URL + model name):
  * gemini - Google Gemini API free tier
  * groq   - Groq free tier, automatic fallback when Gemini is rate-limited or down
  * ollama - a model on your own computer (e.g. qwen2.5-coder:7b): free, private, no limits
The order is set by CG_PROVIDERS (default "gemini,groq,ollama").

`ScriptedLLM` replays fixed answers; it is used by the tests and the offline demo.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, ClassVar

from .config import Settings, settings as default_settings


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    by_provider: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"calls": self.calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "seconds": round(self.seconds, 1),
                "by_provider": self.by_provider}


class LLMError(RuntimeError):
    pass


class BaseLLM:
    def __init__(self):
        self.usage = Usage()

    def complete(self, kind: str, system: str, user: str, temperature: float = 0.2) -> str:
        raise NotImplementedError

    def complete_json(self, kind: str, system: str, user: str, temperature: float = 0.2):
        text = self.complete(kind, system, user + "\n\nReply with JSON only.", temperature)
        return parse_json(text)


def parse_json(text: str):
    """Tolerant JSON extraction (models like to wrap JSON in ```json fences)."""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    candidate = m.group(1) if m else text
    for opener, closer in (("[", "]"), ("{", "}")):
        start, end = candidate.find(opener), candidate.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(candidate[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError(f"Model did not return valid JSON: {text[:300]}")


class OpenAICompatLLM(BaseLLM):
    """Tries each configured provider in order and falls back on rate limits, errors and timeouts.

    Speed matters for a live run: every cloud request has a timeout (CG_LLM_TIMEOUT, default 60 s), the
    SDK's own hidden retries are off, and a provider that just failed is skipped for a while (cooldown)
    instead of being tried, and waited for, again on every call. GEMINI_MODEL may list several models,
    e.g. "gemini-3.8-flash,gemini-3.5-flash": the later ones are fallbacks."""

    # (provider, model) -> time until which it is skipped; shared by all clients in this process
    cooldown: ClassVar[dict[tuple[str, str], float]] = {}

    def __init__(self, cfg: Settings | None = None, retries: int = 1):
        super().__init__()
        from openai import OpenAI

        cfg = cfg or default_settings
        timeout = float(cfg.llm_timeout)
        available: dict[str, list] = {}
        if cfg.gemini_api_key:
            client = OpenAI(api_key=cfg.gemini_api_key, base_url=cfg.gemini_base_url, timeout=timeout, max_retries=0)
            available["gemini"] = [(client, m) for m in _models(cfg.gemini_model)]
        if cfg.groq_api_key:
            client = OpenAI(api_key=cfg.groq_api_key, base_url=cfg.groq_base_url, timeout=timeout, max_retries=0)
            available["groq"] = [(client, m) for m in _models(cfg.groq_model)]
        if cfg.ollama_model:
            # local models can be slow on a laptop: allow up to 10 minutes per answer
            client = OpenAI(api_key="ollama", base_url=cfg.ollama_base_url, timeout=600, max_retries=0)
            available["ollama"] = [(client, m) for m in _models(cfg.ollama_model)]
        order = [p.strip().lower() for p in cfg.providers.split(",") if p.strip()]
        self.providers = [(name, client, model) for name in order for client, model in available.get(name, [])]
        if not self.providers:
            raise LLMError("No LLM configured. In .env set GEMINI_API_KEY (free at aistudio.google.com), "
                           "GROQ_API_KEY, or OLLAMA_MODEL (e.g. qwen2.5-coder:7b) to use a local Ollama model.")
        self.retries = retries

    def _ask(self, name, client, model, system, user, temperature) -> str:
        t0 = time.time()
        args = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        # Gemini 3 models reject sampling parameters; they choose their own
        if not model.startswith("gemini-3"):
            args["temperature"] = temperature
        resp = client.chat.completions.create(**args)
        self.usage.calls += 1
        self.usage.seconds += time.time() - t0
        if resp.usage:
            self.usage.prompt_tokens += resp.usage.prompt_tokens or 0
            self.usage.completion_tokens += resp.usage.completion_tokens or 0
        self.usage.by_provider[name] = self.usage.by_provider.get(name, 0) + 1
        return resp.choices[0].message.content or ""

    def complete(self, kind: str, system: str, user: str, temperature: float = 0.2) -> str:
        errors: list[str] = []
        now = time.time()
        # providers that failed recently go last instead of first, but are never dropped
        ordered = sorted(self.providers, key=lambda p: self.cooldown.get((p[0], p[2]), 0) > now)
        waits: list[tuple[float, tuple]] = []   # rate-limited providers and how long they asked us to wait
        for provider in ordered:
            text, wait = self._try(provider, system, user, temperature, errors)
            if text is not None:
                return text
            if wait is not None:
                waits.append((wait, provider))
        # every provider failed, some only because of a per-minute limit: wait (briefly) and try those again
        for attempt in range(self.retries):
            if not waits:
                break
            wait, provider = min(waits, key=lambda w: w[0])
            time.sleep(min(max(wait, 2.0), 65.0))   # free tiers count per minute: one wait usually clears it
            waits.remove((wait, provider))
            text, wait = self._try(provider, system, user, temperature, errors)
            if text is not None:
                return text
            if wait is not None:
                waits.append((wait, provider))
        raise LLMError("No AI model answered: " + "; ".join(dict.fromkeys(errors)))

    def _try(self, provider, system, user, temperature, errors) -> tuple[str | None, float | None]:
        """One request. Returns (answer, None), or (None, seconds to wait) after a rate limit, or (None, None)."""
        name, client, model = provider
        try:
            text = self._ask(name, client, model, system, user, temperature)
            self.cooldown.pop((name, model), None)
            return text, None
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            low = msg.lower()
            if "429" in msg or "rate" in low or "quota" in low or "exhausted" in low:
                wait = _retry_delay(e, msg)
                self.cooldown[(name, model)] = time.time() + min(wait, 60)
                errors.append(f"{model} hit the free-tier limit (429)")
                return None, wait
            if "timed out" in low or "timeout" in low:
                self.cooldown[(name, model)] = time.time() + 300   # a hanging model: skip it for a while
                errors.append(f"{model} timed out")
            elif "connection" in low:
                self.cooldown[(name, model)] = time.time() + 60
                errors.append(f"{model} not reachable" + (" (is Ollama running?)" if name == "ollama" else ""))
            elif server := re.search(r"\b5\d\d\b", msg):
                self.cooldown[(name, model)] = time.time() + 60
                errors.append(f"{model} busy on the server side ({server.group()})")
            else:
                errors.append(f"{model}: {msg[:200]}")
            return None, None


def _retry_delay(exc: Exception, msg: str) -> float:
    """Seconds the provider asked us to wait (Retry-After header or Gemini's "retry in 12.3s"), else 10."""
    response = getattr(exc, "response", None)
    header = response.headers.get("retry-after") if response is not None and hasattr(response, "headers") else None
    if header and header.replace(".", "", 1).isdigit():
        return float(header)
    m = re.search(r"retry(?:Delay)?[^0-9]{0,12}(\d+(?:\.\d+)?)\s*s", msg, re.IGNORECASE)
    return float(m.group(1)) if m else 10.0


def _models(value: str) -> list[str]:
    return [m.strip() for m in value.split(",") if m.strip()]


class ScriptedLLM(BaseLLM):
    """Offline stand-in. `script` maps a prompt kind to a list of answers (used in order)
    or to a function(user_prompt) -> answer."""

    def __init__(self, script: dict[str, list[str] | Callable[[str], str]]):
        super().__init__()
        self.script = {k: (list(v) if isinstance(v, list) else v) for k, v in script.items()}
        self.prompts: list[tuple[str, str]] = []

    def complete(self, kind: str, system: str, user: str, temperature: float = 0.2) -> str:
        self.prompts.append((kind, user))
        self.usage.calls += 1
        self.usage.by_provider["scripted"] = self.usage.by_provider.get("scripted", 0) + 1
        entry = self.script.get(kind)
        if entry is None:
            return "[]" if kind == "hypothesize" else "No answer scripted."
        if callable(entry):
            return entry(user)
        if not entry:
            raise LLMError(f"Scripted LLM ran out of answers for '{kind}'")
        return entry.pop(0) if len(entry) > 1 else entry[0]


def get_llm(cfg: Settings | None = None) -> BaseLLM:
    return OpenAICompatLLM(cfg)
