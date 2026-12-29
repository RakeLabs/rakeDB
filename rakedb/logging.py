"""Structured logging with structlog. Never logs secrets or SFTP credentials."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

# Keys that must never appear in log output.
_SENSITIVE_KEYS = {
    "password", "passphrase", "private_key", "secret", "token", "api_key",
    "authorization", "auth", "credentials", "private_key_data",
}
_SENSITIVE_SUBSTRINGS = ("password", "passphrase", "secret", "private_key", "token", "authorization")


def _is_sensitive_key(key: object) -> bool:
    kl = str(key).lower()
    return kl in _SENSITIVE_KEYS or any(s in kl for s in _SENSITIVE_SUBSTRINGS)


def _scrub_value(value: Any, depth: int = 0) -> Any:
    """Recursively redact secret-looking keys in nested mappings/sequences."""
    if depth > 8:
        return value
    if isinstance(value, dict):
        return {k: ("***REDACTED***" if _is_sensitive_key(k) else _scrub_value(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        scrubbed = [_scrub_value(v, depth + 1) for v in value]
        return tuple(scrubbed) if isinstance(value, tuple) else scrubbed
    return value


def _scrub(logger: Any, method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    return _scrub_value(event_dict)


def configure_logging(level: str = "INFO", json_logs: bool = True) -> None:
    log_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", stream=sys.stderr, level=log_level)

    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        _scrub,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if json_logs:
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())

    structlog.configure(
        processors=processors,  # type: ignore[arg-type]
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
