from __future__ import annotations

import json

import pytest

from adr.record.redact import REDACTED, Redactor, default_redactor


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-" + "a" * 40,
        "sk-proj-" + "b" * 40,
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "ghp_" + "c" * 36,
        "xoxb-1234567890-abcdef",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----",
    ],
)
def test_builtin_patterns(secret: str) -> None:
    out = default_redactor(f"before {secret} after")
    assert secret not in out and REDACTED in out
    assert out.startswith("before ") and out.endswith(" after")


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter22",
        "API_KEY: abcd1234",
        '{"secret": "s3cr3tvalue"}',
        "auth_token='tok12345'",
    ],
)
def test_key_value_keeps_key(text: str) -> None:
    out = default_redactor(text)
    assert REDACTED in out
    assert out.split(REDACTED)[0].strip("{\"' ").lower()[:4] in text.lower()


def test_leaves_ordinary_text_alone() -> None:
    text = "pytest -q\n48 passed in 1.90s\nTIMEOUT = 30"
    assert default_redactor(text) == text


def test_extra_patterns() -> None:
    assert Redactor([r"CUST-\d{6}"])("id CUST-123456") == f"id {REDACTED}"


def test_dumps_keeps_json_valid_and_hides_quoted_secrets() -> None:
    """Redacting serialized JSON ate the backslash before an escaped quote."""
    out = default_redactor.dumps(
        {"command": 'curl -H "api_key=abcd1234" x && DB_PASSWORD="s3cretpw"'}
    )
    command = json.loads(out)["command"]
    assert "abcd1234" not in command and "s3cretpw" not in command
    assert command.startswith('curl -H "api_key=')
