"""Ollama native (/api/chat) and OpenAI-compatible (/v1/chat/completions) httpx adapters."""

from __future__ import annotations

from typing import Any

import httpx

from janus_wake.core.config import LLMConfig
from janus_wake.engine.llm.base import LLMError, LLMResponse

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com"


class OllamaAdapter:
    """Calls Ollama's native ``/api/chat`` with explicit ``num_ctx`` for 8GB GPU safety."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.base_url = (config.base_url or DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        self.transport = transport

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        options: dict[str, Any] = {"temperature": self.config.temperature}
        if self.config.num_ctx is not None:
            options["num_ctx"] = self.config.num_ctx

        payload: dict[str, Any] = {
            "model": self.config.model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": options,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        del json_schema  # Schema guidance lives in system prompt to keep GBNF fast on 8GB GPUs.

        url = f"{self.base_url}/api/chat"
        is_local = self.base_url.startswith(
            ("http://127.0.0.1", "http://localhost", "http://[::1]")
        )
        try:
            with httpx.Client(
                timeout=self.config.timeout_seconds,
                transport=self.transport,
                trust_env=not is_local,
            ) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama request failed ({url}): {exc}") from exc
        except ValueError as exc:
            raise LLMError(f"Ollama returned invalid JSON envelope: {exc}") from exc

        message = data.get("message") or {}
        content = str(message.get("content") or "")
        return LLMResponse(
            raw_text=content,
            provider="ollama",
            model=str(data.get("model") or self.config.model),
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
        )


class OpenAICompatAdapter:
    """Calls OpenAI or any OpenAI-compatible ``/v1/chat/completions`` endpoint."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.api_key = api_key
        self.base_url = (config.base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        self.transport = transport

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        del json_schema
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        url = f"{self.base_url}/v1/chat/completions"
        is_local = self.base_url.startswith(
            ("http://127.0.0.1", "http://localhost", "http://[::1]")
        )
        try:
            with httpx.Client(
                timeout=self.config.timeout_seconds,
                transport=self.transport,
                trust_env=not is_local,
            ) as client:
                resp = client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible request failed: {exc}") from exc
        except ValueError as exc:
            raise LLMError(f"OpenAI-compatible returned invalid JSON envelope: {exc}") from exc

        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            content = str((choices[0].get("message") or {}).get("content") or "")
        usage = data.get("usage") or {}
        return LLMResponse(
            raw_text=content,
            provider="openai",
            model=str(data.get("model") or self.config.model),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )
