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
    llm = OpenAICompatLLM(Settings(gemini_api_key="g", gemini_model="gemini-3.5-flash", groq_api_key="",
                                   ollama_model="qwen2.5-coder:7b", providers="ollama,gemini"))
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


def test_retired_models_in_old_env_files_are_replaced(monkeypatch):
    from codeguardian.config import Settings
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    s = Settings()
    assert s.gemini_model == "gemini-3.8-flash" and s.groq_model == "openai/gpt-oss-120b"


def test_gemini_3_requests_carry_no_temperature():
    from types import SimpleNamespace

    from codeguardian.config import Settings
    from codeguardian.llm import OpenAICompatLLM
    sent = []

    class Client:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    sent.append(kw)
                    return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    llm = OpenAICompatLLM(Settings(gemini_api_key="g", groq_api_key="", ollama_model=""))
    llm.providers = [("gemini", Client, "gemini-3.8-flash"), ("groq", Client, "openai/gpt-oss-120b")]
    assert llm.complete("x", "s", "u", 0.7) == "ok" and "temperature" not in sent[0]
    llm.providers = llm.providers[1:]
    llm.complete("x", "s", "u", 0.7)
    assert sent[1]["temperature"] == 0.7


def test_several_gemini_models_and_cooldown_after_failure():
    OpenAICompatLLM.cooldown.clear()
    llm = OpenAICompatLLM(Settings(gemini_api_key="g", gemini_model="gemini-a,gemini-b", groq_api_key="",
                                   ollama_model=""), retries=0)
    assert [p[2] for p in llm.providers] == ["gemini-a", "gemini-b"]
    slow = _FakeClient(fail_with="Request timed out.")
    llm.providers = [("gemini", slow, "gemini-a"), ("gemini", _FakeClient(text="from b"), "gemini-b")]
    assert llm.complete("x", "s", "u") == "from b"
    calls = []
    slow.chat.completions.create = lambda **kw: calls.append(kw)
    assert llm.complete("x", "s", "u") == "from b" and calls == []   # the timed-out model is skipped
    OpenAICompatLLM.cooldown.clear()


def test_rate_limited_provider_is_retried_after_its_delay_not_dropped(monkeypatch):
    OpenAICompatLLM.cooldown.clear()
    import codeguardian.llm as llm_mod
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    llm = OpenAICompatLLM(Settings(gemini_api_key="g", gemini_model="gemini-a", groq_api_key="",
                                   ollama_model="local"), retries=1)
    answers = iter([RuntimeError("Error code: 429 - quota exceeded, please retry in 3s"), "late answer"])

    def create(**kw):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=a))])

    gem = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    llm.providers = [("gemini", gem, "gemini-a"), ("ollama", _FakeClient(fail_with="Connection error."), "local")]
    assert llm.complete("x", "s", "u") == "late answer"
    # next call: the rate-limited model is still tried (last), never dropped
    OpenAICompatLLM.cooldown.clear()
