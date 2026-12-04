"""Settings for CodeGuardian, read from environment variables (or a .env file)."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


# Free models that have been retired, and what replaced them. Older .env files still name them.
RETIRED_MODELS = {"gemini-2.5-flash": "gemini-3.8-flash", "gemini-2.5-pro": "gemini-3.8-flash",
                  "gemini-2.0-flash": "gemini-3.8-flash", "gemini-1.5-flash": "gemini-3.8-flash",
                  "llama-3.3-70b-versatile": "openai/gpt-oss-120b", "llama-3.1-8b-instant": "openai/gpt-oss-120b"}


def _model(name: str, default: str) -> str:
    """One model name, or several separated by commas (later ones are fallbacks)."""
    value = os.environ.get(name, "").strip() or default
    names = [RETIRED_MODELS.get(m.strip(), m.strip()) for m in value.split(",") if m.strip()]
    return ",".join(dict.fromkeys(names))


@dataclass
class Settings:
    # LLM providers (both free tiers, both OpenAI-compatible)
    gemini_api_key: str = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: _model("GEMINI_MODEL", "gemini-3.8-flash,gemini-3.5-flash,gemini-3.5-flash-lite"))
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    groq_api_key: str = field(default_factory=lambda: os.environ.get("GROQ_API_KEY", ""))
    groq_model: str = field(default_factory=lambda: _model("GROQ_MODEL", "openai/gpt-oss-120b"))
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Ollama: a model running on your own computer (free, no key, no daily limit)
    ollama_model: str = field(default_factory=lambda: os.environ.get("OLLAMA_MODEL", ""))
    ollama_base_url: str = field(default_factory=lambda: os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"))
    # order to try providers in; unknown or unconfigured ones are skipped
    providers: str = field(default_factory=lambda: os.environ.get("CG_PROVIDERS", "gemini,groq,ollama"))
    # seconds to wait for one answer from a cloud model before falling back to the next one
    llm_timeout: int = field(default_factory=lambda: _int("CG_LLM_TIMEOUT", 60))

    # GitHub (only needed to open Pull Requests)
    github_token: str = field(default_factory=lambda: os.environ.get("GITHUB_TOKEN", ""))

    # Agent behaviour
    max_attempts: int = field(default_factory=lambda: _int("CG_MAX_ATTEMPTS", 3))
    hard_max_attempts: int = field(default_factory=lambda: _int("CG_HARD_MAX_ATTEMPTS", 4))
    flaky_reruns: int = field(default_factory=lambda: _int("CG_FLAKY_RERUNS", 3))
    test_timeout: int = field(default_factory=lambda: _int("CG_TEST_TIMEOUT", 10))  # per test, seconds
    suite_timeout: int = field(default_factory=lambda: _int("CG_SUITE_TIMEOUT", 300))  # whole run, seconds
    max_diff_lines: int = field(default_factory=lambda: _int("CG_MAX_DIFF_LINES", 60))
    top_suspicious: int = field(default_factory=lambda: _int("CG_TOP_SUSPICIOUS", 8))
    impact_samples: int = field(default_factory=lambda: _int("CG_IMPACT_SAMPLES", 300))
    workspace_root: str = field(default_factory=lambda: os.environ.get("CG_WORKSPACE", os.path.join(tempfile.gettempdir(), "codeguardian_runs")))

    # Advanced features (each can be switched off for ablations or to save free-tier calls)
    scan_first: bool = field(default_factory=lambda: _bool("CG_SCAN_FIRST", True))   # report bugs, fix on approval
    candidates: int = field(default_factory=lambda: _int("CG_CANDIDATES", 2))        # best-of-N fixes per attempt
    probes: bool = field(default_factory=lambda: _bool("CG_PROBES", True))            # sandbox probes for hypotheses
    bisect: bool = field(default_factory=lambda: _bool("CG_BISECT", True))            # bug-origin finder
    repro_tests: bool = field(default_factory=lambda: _bool("CG_REPRO_TESTS", True))  # write a regression test
    mutation: bool = field(default_factory=lambda: _bool("CG_MUTATION", True))        # test strength check
    max_mutants: int = field(default_factory=lambda: _int("CG_MAX_MUTANTS", 10))
    # run only these pytest paths instead of the whole suite, e.g. "tests/unit" (space-separated)
    test_paths: str = field(default_factory=lambda: os.environ.get("CG_TEST_PATHS", ""))
    # suites bigger than this run only related tests while searching (full suite once on the chosen fix)
    focus_threshold: int = field(default_factory=lambda: _int("CG_FOCUS_THRESHOLD", 150))
    docker_image: str = field(default_factory=lambda: os.environ.get("CG_DOCKER_IMAGE", ""))


settings = Settings()
