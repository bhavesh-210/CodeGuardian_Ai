"""LLM client: free tiers only.

Main provider: Google Gemini API free tier (OpenAI-compatible endpoint).
Fallback: Groq free tier, used automatically when Gemini is rate-limited or down.
Both speak the OpenAI chat API, so switching is only a base URL + model name.

`ScriptedLLM` replays fixed answers; it is used by the tests and the offline demo.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable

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
    """Tries each configured provider in order; falls back on rate limits and errors."""

    def __init__(self, cfg: Settings | None = None, retries: int = 2):
        super().__init__()
        from openai import OpenAI

        cfg = cfg or default_settings
        self.providers = []
        if cfg.gemini_api_key:
            self.providers.append(("gemini", OpenAI(api_key=cfg.gemini_api_key, base_url=cfg.gemini_base_url), cfg.gemini_model))
        if cfg.groq_api_key:
            self.providers.append(("groq", OpenAI(api_key=cfg.groq_api_key, base_url=cfg.groq_base_url), cfg.groq_model))
        if not self.providers:
            raise LLMError("No LLM key found. Set GEMINI_API_KEY (free at aistudio.google.com) and/or GROQ_API_KEY in .env")
        self.retries = retries

    def complete(self, kind: str, system: str, user: str, temperature: float = 0.2) -> str:
        errors = []
        for name, client, model in self.providers:
            for attempt in range(self.retries + 1):
                t0 = time.time()
                try:
                    resp = client.chat.completions.create(
                        model=model, temperature=temperature,
                        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    )
                    self.usage.calls += 1
                    self.usage.seconds += time.time() - t0
                    if resp.usage:
                        self.usage.prompt_tokens += resp.usage.prompt_tokens or 0
                        self.usage.completion_tokens += resp.usage.completion_tokens or 0
                    self.usage.by_provider[name] = self.usage.by_provider.get(name, 0) + 1
                    return resp.choices[0].message.content or ""
                except Exception as e:  # noqa: BLE001
                    msg = str(e)
                    errors.append(f"{name}: {msg[:200]}")
                    rate_limited = "429" in msg or "rate" in msg.lower() or "quota" in msg.lower()
                    if rate_limited and attempt < self.retries:
                        time.sleep(5 * (attempt + 1))
                        continue
                    break  # move on to the next provider
        raise LLMError("All LLM providers failed: " + " | ".join(errors))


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
