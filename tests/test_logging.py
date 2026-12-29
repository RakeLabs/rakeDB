"""Structured logging must never leak secrets, including nested payloads."""

from __future__ import annotations

from rakedb.logging import _scrub


def test_scrub_redacts_top_level_secret_keys() -> None:
    out = _scrub(None, "info", {"event": "x", "password": "p", "authorization": "Bearer t"})
    assert out["password"] == "***REDACTED***"
    assert out["authorization"] == "***REDACTED***"
    assert out["event"] == "x"


def test_scrub_redacts_nested_secret_keys() -> None:
    out = _scrub(None, "info", {
        "event": "connect",
        "connection": {"password": "p", "host": "h"},
        "nested": {"token": "t", "ok": 1},
        "items": [{"api_key": "k", "name": "n"}],
        "tuple": ({"secret": "s"},),
    })
    assert out["connection"]["password"] == "***REDACTED***"
    assert out["connection"]["host"] == "h"
    assert out["nested"]["token"] == "***REDACTED***"
    assert out["nested"]["ok"] == 1
    assert out["items"][0]["api_key"] == "***REDACTED***"
    assert out["items"][0]["name"] == "n"
    assert out["tuple"][0]["secret"] == "***REDACTED***"
