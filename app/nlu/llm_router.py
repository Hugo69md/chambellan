"""OpenAI-compatible providers, tried in order (CLAUDE.md §4). One that fails sits out a while."""

import time
from dataclasses import dataclass, field
from typing import Any

import openai
import structlog
from openai import AsyncOpenAI

from app.config import Settings

log = structlog.get_logger()

GROQ_URL = "https://api.groq.com/openai/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"


class AllProvidersDown(Exception):
    pass


@dataclass
class Provider:
    name: str
    client: Any  # AsyncOpenAI; Any so tests can pass a fake
    model: str
    extra: dict[str, Any] = field(default_factory=dict)
    down_until: float = 0.0
    calls: int = 0  # since start, for /status later


def _pause_s(err: openai.APIError) -> int:
    status = getattr(err, "status_code", None)
    if isinstance(err, openai.RateLimitError):
        # Groq says how long: seconds for a per-minute cap, hours for a daily one.
        try:
            return int(float(err.response.headers.get("retry-after", "60"))) + 1
        except ValueError:
            return 60
    if status == 400:  # this request was bad (e.g. malformed tool call), not the provider
        return 0
    return 60  # down, timeout, auth


class LLMRouter:
    # ponytail: reacts to 429s instead of counting tokens ahead of them; one user stays far
    # below the limits and a 429 costs nothing but a fallback.
    def __init__(self, providers: list[Provider]) -> None:
        self.providers = providers

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Any:
        """The first provider's reply message (with tool_calls). Raises AllProvidersDown."""
        for p in self.providers:
            if time.monotonic() < p.down_until:
                continue
            try:
                resp = await p.client.chat.completions.create(
                    model=p.model,
                    messages=messages,
                    tools=tools,
                    tool_choice="required",
                    temperature=0.1,
                    extra_body=p.extra or None,
                )
            except openai.APIError as e:
                p.down_until = time.monotonic() + _pause_s(e)
                log.warning("llm_failed", provider=p.name, status=getattr(e, "status_code", None))
                continue
            if not resp.choices:  # OpenRouter can answer 200 with an error and no choices
                log.warning("llm_empty", provider=p.name)
                continue
            p.calls += 1
            log.info("llm_call", provider=p.name)
            return resp.choices[0].message
        raise AllProvidersDown


def _client(key: str, url: str, timeout: float) -> AsyncOpenAI:
    return AsyncOpenAI(api_key=key, base_url=url, max_retries=0, timeout=timeout)


def groq_client(s: Settings) -> AsyncOpenAI | None:
    """Also used for speech-to-text."""
    key = s.groq_api_key.get_secret_value() if s.groq_api_key else ""
    return _client(key, GROQ_URL, 60) if key else None


def router_from_settings(s: Settings) -> LLMRouter | None:
    providers = []
    if groq := groq_client(s):
        # Benchmarked 2026-12-19 on French/mixed messages: 120b best, 20b close behind; each
        # model has its own per-minute limit, so 20b takes over when 120b is capped.
        # Low reasoning effort: reasoning tokens count against Groq's tokens/min.
        low = {"reasoning_effort": "low"}
        providers.append(Provider("groq-120b", groq, "openai/gpt-oss-120b", low))
        providers.append(Provider("groq-20b", groq, "openai/gpt-oss-20b", low))
    if s.openrouter_api_key and s.openrouter_models:
        client = _client(s.openrouter_api_key.get_secret_value(), OPENROUTER_URL, 30)
        models = s.openrouter_models
        providers.append(Provider("openrouter", client, models[0], {"models": models}))
    # ponytail: Ollama Cloud (CLAUDE.md §4) is one more Provider once Hugo has a key.
    return LLMRouter(providers) if providers else None
