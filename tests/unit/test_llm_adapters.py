"""Unit tests for httpx LLM adapters and JSON/think-block extraction."""

from __future__ import annotations

import json

import httpx
import pytest

from janus_wake.core.config import LLMConfig
from janus_wake.engine.llm.anthropic import AnthropicAdapter
from janus_wake.engine.llm.base import LLMError, extract_json_object
from janus_wake.engine.llm.gemini import GeminiAdapter
from janus_wake.engine.llm.openai_compat import OllamaAdapter, OpenAICompatAdapter


def test_extract_json_strips_think_block_and_fences() -> None:
    raw = (
        "<think>Let me analyze the deltas carefully.</think>\n"
        "```json\n"
        '{"summary": "ok", "operations": []}\n'
        "```"
    )
    assert extract_json_object(raw) == {"summary": "ok", "operations": []}

    with pytest.raises(LLMError):
        extract_json_object("no json here at all")


def test_ollama_adapter_passes_num_ctx_and_think_false() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "qwen3:8b",
                "message": {"content": '{"summary":"done","operations":[]}'},
                "prompt_eval_count": 321,
                "eval_count": 45,
            },
        )

    cfg = LLMConfig(provider="ollama", model="qwen3:8b", num_ctx=8192, temperature=0.1)
    adapter = OllamaAdapter(cfg, transport=httpx.MockTransport(handler))
    resp = adapter.generate_json(system_prompt="sys", user_prompt="usr")

    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["think"] is False
    assert body["format"] == "json"
    assert body["options"]["num_ctx"] == 8192
    assert resp.input_tokens == 321
    assert resp.output_tokens == 45


def test_openai_anthropic_and_gemini_adapters_use_headers_safely() -> None:
    def openai_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        return httpx.Response(
            200,
            json={
                "model": "gpt-test",
                "choices": [{"message": {"content": '{"summary":"o","operations":[]}'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    o_resp = OpenAICompatAdapter(
        LLMConfig(provider="openai", model="gpt-test"),
        api_key="sk-test",
        transport=httpx.MockTransport(openai_handler),
    ).generate_json(system_prompt="s", user_prompt="u")
    assert (o_resp.input_tokens, o_resp.output_tokens) == (100, 20)

    def anthropic_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "ant-test"
        return httpx.Response(
            200,
            json={
                "model": "claude-test",
                "content": [{"type": "text", "text": '{"summary":"a","operations":[]}'}],
                "usage": {"input_tokens": 80, "output_tokens": 15},
            },
        )

    a_resp = AnthropicAdapter(
        LLMConfig(provider="anthropic", model="claude-test"),
        api_key="ant-test",
        transport=httpx.MockTransport(anthropic_handler),
    ).generate_json(system_prompt="s", user_prompt="u")
    assert (a_resp.input_tokens, a_resp.output_tokens) == (80, 15)

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        # API key MUST ride in header, never query string.
        assert "key=" not in str(request.url)
        assert request.headers["x-goog-api-key"] == "gem-test"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"summary":"g","operations":[]}'}]}}
                ],
                "usageMetadata": {"promptTokenCount": 70, "candidatesTokenCount": 12},
            },
        )

    g_resp = GeminiAdapter(
        LLMConfig(provider="gemini", model="gemini-test"),
        api_key="gem-test",
        transport=httpx.MockTransport(gemini_handler),
    ).generate_json(system_prompt="s", user_prompt="u")
    assert (g_resp.input_tokens, g_resp.output_tokens) == (70, 12)
