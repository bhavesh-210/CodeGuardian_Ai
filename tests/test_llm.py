"""LLM client: JSON parsing and provider fallback (no network needed)."""
from types import SimpleNamespace

import pytest

from codeguardian.config import Settings
from codeguardian.llm import LLMError, OpenAICompatLLM, parse_json


def test_parse_json_handles_fences_and_chatter():
    assert parse_json('Sure!\n```json\n[{"cause": "x"}]\n```') == [{"cause": "x"}]
    assert parse_json('{"a": 1} trailing words') == {"a": 1}
    with pytest.raises(LLMError):
        parse_json("no json here")


def test_no_keys_gives_clear_error():
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        OpenAICompatLLM(Settings(gemini_api_key="", groq_api_key="", ollama_model=""))


def test_provider_order_and_ollama():
    llm = OpenAICompatLLM(Settings(gemini_api_key="g", groq_api_key="", ollama_model="qwen2.5-coder:7b",
                                   providers="ollama,gemini"))
    assert [p[0] for p in llm.providers] == ["ollama", "gemini"]
    assert llm.providers[0][2] == "qwen2.5-coder:7b"
    only_local = OpenAICompatLLM(Settings(gemini_api_key="", groq_api_key="", ollama_model="qwen2.5-coder:7b"))
    assert [p[0] for p in only_local.providers] == ["ollama"]


class _FakeClient:
    def __init__(self, fail_with=None, text="ok"):
        self.fail_with, self.text = fail_with, text
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        if self.fail_with:
            raise RuntimeError(self.fail_with)
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.text))], usage=usage)


def test_falls_back_to_groq_when_gemini_fails():
    llm = OpenAICompatLLM(Settings(gemini_api_key="g", groq_api_key="q", ollama_model=""), retries=0)
    llm.providers = [("gemini", _FakeClient(fail_with="500 server error"), "m1"),
                     ("groq", _FakeClient(text="from groq"), "m2")]
    assert llm.complete("fix", "sys", "user") == "from groq"
    assert llm.usage.by_provider == {"groq": 1}
    assert llm.usage.prompt_tokens == 10
