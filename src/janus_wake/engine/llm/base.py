"""Shared LLM adapter protocol, response model, JSON extractor, and provider factory."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from janus_wake.core.config import LLMConfig
from janus_wake.core.secrets import SecretStore

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when an LLM provider call fails or returns unusable output."""


@dataclass(frozen=True)
class LLMResponse:
    raw_text: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


class LLMAdapter(Protocol):
    """Minimal provider-agnostic interface for structured JSON generation."""

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse: ...


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a single JSON object, stripping ``<think>`` blocks and Markdown code fences."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    if not cleaned:
        raise LLMError("LLM returned empty response text.")

    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
    except ValueError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMError(
                f"Could not locate JSON object in LLM output: {cleaned[:240]!r}"
            ) from None
        try:
            parsed = json.loads(cleaned[start : end + 1])
        except ValueError as exc:
            raise LLMError(f"Invalid JSON in LLM output: {exc}") from exc

    if not isinstance(parsed, dict):
        raise LLMError(f"Expected top-level JSON object, got {type(parsed).__name__}.")
    return parsed


def build_adapter(
    cfg: LLMConfig,
    secrets: SecretStore,
    *,
    transport: httpx.BaseTransport | None = None,
) -> LLMAdapter:
    """Instantiate the configured httpx LLM adapter without heavy SDK dependencies."""
    from janus_wake.engine.llm.anthropic import AnthropicAdapter
    from janus_wake.engine.llm.gemini import GeminiAdapter
    from janus_wake.engine.llm.openai_compat import OllamaAdapter, OpenAICompatAdapter

    api_key = secrets.get(cfg.api_key_ref) if cfg.api_key_ref else None

    if cfg.provider == "ollama":
        return OllamaAdapter(cfg, transport=transport)
    if cfg.provider == "openai":
        key = api_key or secrets.get("OPENAI_API_KEY")
        if not key and not cfg.base_url:
            raise LLMError(
                "Missing OpenAI API key. Set llm.api_key_ref in keyring/.env or OPENAI_API_KEY."
            )
        return OpenAICompatAdapter(cfg, api_key=key, transport=transport)
    if cfg.provider == "anthropic":
        key = api_key or secrets.get("ANTHROPIC_API_KEY")
        if not key:
            raise LLMError(
                "Missing Anthropic API key. Set llm.api_key_ref in keyring/.env "
                "or ANTHROPIC_API_KEY."
            )
        return AnthropicAdapter(cfg, api_key=key, transport=transport)
    if cfg.provider == "gemini":
        key = api_key or secrets.get("GEMINI_API_KEY")
        if not key:
            raise LLMError(
                "Missing Gemini API key. Set llm.api_key_ref in keyring/.env or GEMINI_API_KEY."
            )
        return GeminiAdapter(cfg, api_key=key, transport=transport)
    raise LLMError(f"Unsupported LLM provider: {cfg.provider!r}")
