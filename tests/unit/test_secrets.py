"""Unit tests for SecretStore (keyring mocked + .env fallback) and redaction."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from janus_wake.core.secrets import SecretStore, format_dotenv, parse_dotenv, redact


def test_dotenv_fallback_lifecycle_and_no_leak(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    store = SecretStore(env_file, use_keyring=False, allow_process_env=False)

    assert store.masked_source("GH_TOKEN") == "missing"
    source = store.set("GH_TOKEN", "secret value #1", prefer_keyring=False)
    assert source == "dotenv"
    assert store.get("GH_TOKEN") == "secret value #1"
    assert store.masked_source("GH_TOKEN") == "dotenv"
    assert store.has("GH_TOKEN") is True

    assert store.delete("GH_TOKEN") is True
    assert store.get("GH_TOKEN") is None
    assert store.masked_source("GH_TOKEN") == "missing"


def test_keyring_preferred_over_dotenv(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    store = SecretStore(env_file, use_keyring=True, allow_process_env=False)
    store.set("OPENAI_KEY", "dotenv-val", prefer_keyring=False)

    with (
        patch("janus_wake.core.secrets.keyring.get_password", return_value="keyring-val"),
        patch("janus_wake.core.secrets.keyring.set_password") as mock_set,
    ):
        assert store.get("OPENAI_KEY") == "keyring-val"
        assert store.masked_source("OPENAI_KEY") == "keyring"
        assert store.set("OPENAI_KEY", "new-secret") == "keyring"
        mock_set.assert_called_once()


def test_redact_strips_known_secrets() -> None:
    output = redact("token=abcd1234efgh and short=abc", ["abcd1234efgh", "abc"])
    assert "abcd1234efgh" not in output
    assert "***REDACTED***" in output
    assert "short=abc" in output


@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain_token_123",
        r"a\b c",
        r"C:\Users\alice\token",
        r"\\",
        "\\",
        "abc\\",
        r"abc\\",
        r'say "hi"',
        '""',
        "it's",
        "''",
        r'\"',
        r'\\"',
        r'\\\"',
        r"a\nb",
        r'path="C:\a b\c"',
        "a#b",
        "a=b",
        "  leading and trailing  ",
        "tab\there",
        "\x0bform\x0cfeed",
    ],
)
def test_dotenv_roundtrip_escapes_and_special_chars(value: str) -> None:
    formatted = format_dotenv({"KEY": value})
    parsed = parse_dotenv(formatted)
    assert parsed == {"KEY": value}


def test_parse_dotenv_comments_single_quotes_and_unquoted_paths() -> None:
    raw = "\n".join(
        [
            "# Comment line",
            "",
            "SINGLE='a\\\\b'",
            r"UNQUOTED=C:\foo\bar",
            "EMPTY=",
            r'HAND_PATH="C:\temp"',
            r'LONE_TRAILING="abc\"',
        ]
    )
    assert parse_dotenv(raw) == {
        "SINGLE": r"a\\b",
        "UNQUOTED": r"C:\foo\bar",
        "EMPTY": "",
        "HAND_PATH": r"C:\temp",
        "LONE_TRAILING": "abc\\",
    }


def test_secret_store_dotenv_roundtrip_backslashes_and_quotes(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    store = SecretStore(env_file, use_keyring=False, allow_process_env=False)
    samples = {
        "WIN_PATH": r"C:\Users\alice\my secret\token",
        "QUOTED": r'p@ss="123" \ #test',
        "TRAILING_BS": "secret\\",
    }
    for key, val in samples.items():
        assert store.set(key, val, prefer_keyring=False) == "dotenv"
    for key, val in samples.items():
        assert store.get(key) == val
