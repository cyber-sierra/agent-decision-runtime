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
        "glpat-" + "d" * 20,
        "npm_" + "e" * 36,
        "sk_live_" + "f" * 24,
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


@pytest.mark.parametrize(
    ("text", "secret", "kept"),
    [
        ("Authorization: Bearer abcdef0123456789abcdef", "abcdef0123456789abcdef", "Bearer "),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA==", "Basic "),
        ("export GITLAB_TOKEN=glpatlike0123abcd", "glpatlike0123abcd", "GITLAB_TOKEN="),
        ("export NPM_TOKEN=abcd1234efgh", "abcd1234efgh", "NPM_TOKEN="),
        ("DATABASE_URL=postgres://app:hunter2pass@db/prod", "hunter2pass", "postgres://app:"),
        ("mysql --password hunter22 -u root", "hunter22", "--password "),
        ('DB_PASSWORD="s3cretpw"', "s3cretpw", 'DB_PASSWORD="'),
        ('{"password": "correct horse battery staple"}', "horse battery", '"password": "'),
        ('{"access_token": "abcd1234efgh"}', "abcd1234efgh", '"access_token": "'),
        ('{"auth_token": "tok12345"}', "tok12345", '"auth_token": "'),
        ('"token": "abc12345xyz"', "abc12345xyz", '"token": "'),
        ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop", "Bearer "),
        ("curl -u admin:s3cretpass https://x", "s3cretpass", "-u admin:"),
        ("redis://:p4ssw0rd@host:6379", "p4ssw0rd", "redis://:"),
    ],
)
def test_more_secret_shapes(text: str, secret: str, kept: str) -> None:
    out = default_redactor(text)
    assert secret not in out and REDACTED in out, out
    assert kept in out


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=1024",
        "max_tokens: 4096",
        "token_count: 1234",
        "Use tokenizer=cl100k_base",
        '{"input_tokens": 22, "output_tokens": 6409}',
        "Use a bearer token in basic authentication.",
        "token counting is slow",
        "https://example.com/path:8080/x",
    ],
)
def test_ordinary_text_with_secret_words_stays(text: str) -> None:
    assert default_redactor(text) == text
