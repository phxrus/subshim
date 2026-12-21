"""Structured logging configuration for Subshim.

Structlog events and stdlib ``subshim.*`` loggers share one processor chain and
one stdout handler, so ``logging.level``, ``format``, ``extra_fields`` and
``suppress`` apply to both. Credentials are scrubbed from every record before
rendering.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable, Mapping
from typing import IO, Any

import structlog
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from subshim.core.config import LoggingConfig, get_settings

_LEVELS: dict[str, int] = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

_CREDENTIAL_KEYS = frozenset(
    {
        "u",
        "p",
        "t",
        "s",
        "user",
        "username",
        "password",
        "pass",
        "passwd",
        "token",
        "salt",
        "secret",
        "authorization",
        "proxy_authorization",
        "cookie",
        "set_cookie",
        "api_key",
        "apikey",
        "access_token",
        "credential",
        "credentials",
    }
)
_CREDENTIAL_MARKERS = (
    "password",
    "passwd",
    "token",
    "secret",
    "authorization",
    "credential",
    "api_key",
    "apikey",
    "access_token",
)
_SECRET_PARAM_RE = re.compile(
    r"(?i)(?P<prefix>^|[?&\s])"
    r"(?P<key>u|p|t|s|user|username|password|pass|token|salt|"
    r"api[_-]?key|access_token)=[^&\s\"']*",
    re.MULTILINE,
)
_JSON_SECRET_RE = re.compile(
    r'(?i)(?P<key>"(?:u|p|t|s|user|username|password|pass|token|salt|'
    r'api[_-]?key|access_token)"\s*:\s*)"[^"]*"'
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(?P<key>authorization|proxy-authorization|set-cookie|cookie)\b"
    r"\s*[:=]\s*[^\r\n,]+"
)
_BEARER_RE = re.compile(r"(?i)\b(?P<scheme>basic|bearer)\s+[A-Za-z0-9._~+/=-]+")
_URL_USERINFO_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^\s/@]+@")
_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
        "_from_structlog",
        "_logger",
        "_name",
    }
)


def _is_secret_key(key: str) -> bool:
    lower = key.lower().replace("-", "_")
    if lower in _CREDENTIAL_KEYS:
        return True
    return any(marker in lower for marker in _CREDENTIAL_MARKERS)


def _configured_secrets() -> list[str]:
    try:
        settings = get_settings()
    except RuntimeError:
        return []
    secrets: set[str] = set()
    for upstream in getattr(settings, "upstreams", []):
        for attr in ("username", "password", "token"):
            value = getattr(upstream, attr, None)
            if value:
                secrets.add(str(value))
        extra = getattr(upstream, "extra", None)
        if isinstance(extra, Mapping):
            for key, value in extra.items():
                if _is_secret_key(str(key)) and isinstance(value, str) and value:
                    secrets.add(value)
    for client in getattr(settings, "clients", []):
        for attr in ("username", "password"):
            value = getattr(client, attr, None)
            if value:
                secrets.add(str(value))
    return sorted((s for s in secrets if s and s != "***"), key=len, reverse=True)


def redact_text(text: str) -> str:
    """Scrub credential values and auth headers from ``text``."""
    redacted = _SECRET_PARAM_RE.sub(
        lambda m: f"{m.group('prefix')}{m.group('key')}=***", text
    )
    redacted = _JSON_SECRET_RE.sub(lambda m: f'{m.group("key")}"***"', redacted)
    redacted = _AUTH_HEADER_RE.sub(lambda m: f"{m.group('key')}: ***", redacted)
    redacted = _BEARER_RE.sub(lambda m: f"{m.group('scheme')} ***", redacted)
    redacted = _URL_USERINFO_RE.sub(r"\1***@", redacted)
    for secret in _configured_secrets():
        redacted = redacted.replace(secret, "***")
    return redacted


def sanitize_url(url: str) -> str:
    """Return a log-safe URL with credential parameters removed."""
    return redact_text(url)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: ("***" if _is_secret_key(str(key)) else _redact_value(nested))
            for key, nested in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    return value


def _redact_processor(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    for key in list(event_dict):
        if _is_secret_key(str(key)):
            event_dict[key] = "***"
        else:
            event_dict[key] = _redact_value(event_dict[key])
    return event_dict


def _add_extra_fields(extra_fields: Mapping[str, str]) -> Processor:
    def processor(
        logger: WrappedLogger, method_name: str, event_dict: EventDict
    ) -> EventDict:
        for key, value in extra_fields.items():
            event_dict.setdefault(key, value)
        return event_dict

    return processor


def _merge_record_extras(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    """Expose ``logging`` ``extra=...`` fields as structured event fields."""
    record = event_dict.get("_record")
    if not isinstance(record, logging.LogRecord):
        return event_dict
    for key, value in record.__dict__.items():
        if key not in _STANDARD_RECORD_ATTRS and key not in event_dict:
            event_dict[key] = value
    return event_dict


def _shared_processors(extra_fields: Mapping[str, str]) -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _merge_record_extras,
        _add_extra_fields(extra_fields),
        _redact_processor,
    ]


class _SubshimStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Marker subclass that always writes to the current ``sys.stdout``."""

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


class _SuppressFilter(logging.Filter):
    def __init__(self, names: Iterable[str]) -> None:
        super().__init__()
        self._names = tuple(name.strip() for name in names if name.strip())

    def filter(self, record: logging.LogRecord) -> bool:
        for name in self._names:
            if record.name == name or record.name.startswith(f"{name}."):
                return False
        return True


def configure_logging(config: LoggingConfig, *, stream: IO[str] | None = None) -> None:
    """Apply ``settings.logging`` to structlog and stdlib logging.

    The default writes to the current ``sys.stdout`` (server mode); adapters
    whose own protocol owns stdout, such as the MCP stdio server, pass
    ``stream=sys.stderr`` instead.
    """
    level = _LEVELS.get(config.level.strip().lower(), logging.INFO)
    log_format = config.format.strip().lower()
    renderer: Processor
    if log_format == "console":
        renderer = structlog.dev.ConsoleRenderer(colors=False)
    else:
        renderer = structlog.processors.JSONRenderer()

    processors = _shared_processors(config.extra_fields)
    formatter = ProcessorFormatter(
        foreign_pre_chain=processors,
        processors=[ProcessorFormatter.remove_processors_meta, renderer],
    )
    handler: logging.Handler = (
        _SubshimStreamHandler(sys.stdout)
        if stream is None
        else logging.StreamHandler(stream)
    )
    handler.setFormatter(formatter)
    handler.addFilter(_SuppressFilter(config.suppress))

    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing, _SubshimStreamHandler):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("subshim").setLevel(level)

    structlog.configure(
        processors=[*processors, ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
