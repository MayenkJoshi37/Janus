"""Google Gemini generateContent httpx adapter (uses x-goog-api-key header, never URL query)."""

from __future__ import annotations

from typing import Any

import httpx

from janus_wake.core.config import LLMConfig
from janus_wake.engine.llm.base import LLMError, LLMResponse

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"


class GeminiAdapter:
    def __init__(
        self,
        config: LLMConfig,
        *,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.api_key = api_key
        self.base_url = (config.base_url or DEFAULT_GEMINI_BASE_URL).rstrip("/")
        self.transport = transport

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        del json_schema
        url = f"{self.base_url}/v1beta/models/{self.config.model}:generateContent"
        headers = {
            "x-goog-api-key": self.api_key,
            "content-type": "application/json",
        }
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": self.config.temperature,
                "responseMimeType": "application/json",
            },
        }
        try:
            with httpx.Client(
                timeout=self.config.timeout_seconds,
                transport=self.transport,
            ) as client:
                resp = client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini request failed: {exc}") from exc
        except ValueError as exc:
            raise LLMError(f"Gemini returned invalid JSON envelope: {exc}") from exc

        candidates = data.get("candidates") or []
        parts: list[str] = []
        if candidates and isinstance(candidates[0], dict):
            content_parts = (candidates[0].get("content") or {}).get("parts") or []
            parts = [str(p.get("text") or "") for p in content_parts if isinstance(p, dict)]
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            raw_text="".join(parts),
            provider="gemini",
            model=self.config.model,
            input_tokens=int(usage.get("promptTokenCount") or 0),
            output_tokens=int(usage.get("candidatesTokenCount") or 0),
        )
