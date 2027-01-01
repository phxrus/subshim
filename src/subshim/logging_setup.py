"""Structured logging configuration for Subshim.

Structlog events and stdlib ``subshim.*`` loggers share one processor chain and
one stdout handler, so ``logging.level``, ``format``, ``extra_fields`` and
``suppress`` apply to both. Credentials are scrubbed from every record before
rendering, and every rendered field value is capped at
``MAX_LOGGED_VALUE_CHARS`` characters with a truncation marker carrying the
original length. The existing DEBUG-only ``startup_config`` dump is exempt so
its masked effective-config JSON stays parseable.

Two renderers (R1):

* ``console`` (default, owner decision): a single human line per event::

      <timestamp> <LEVEL> <component> <message>  [key=value ...]

  ``LEVEL`` is a 4-char padded name (``DBG ``/``INFO``/``WARN``/``ERR ``/``CRIT``),
  ``component`` is the last logger segment, fields are sorted by name and
  values containing spaces, ``=``, ``&`` or quotes are double-quoted. Only the
  level label is ANSI-colored (DBG cyan, INFO green, WARN yellow, ERR red,
  CRIT bold red); the rest of the line stays plain. Colors are always emitted
  except when ``NO_COLOR`` is set (owner decision: colors stay on for non-TTY
  ``docker logs``/Portainer/filters too).
* ``json``: one JSON object per line, existing field names unchanged
  plus ``level`` and ``timestamp``.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import sys
import urllib.parse
from collections.abc import Iterable, Mapping
from typing import IO, Any

import structlog
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from subshim.core.config import LoggingConfig, get_settings
from subshim.core.config_secrets import SECRET_ENV_VARS

_LEVELS: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

#: 4-char padded console level names (R2; exactly five levels).
_SHORT_LEVELS = {
    "debug": "DBG ",
    "info": "INFO",
    "warning": "WARN",
    "error": "ERR ",
    "critical": "CRIT",
}

#: Maximum characters rendered for one field value. Oversized strings and
#: structured values are replaced by a bounded prefix plus a truncation marker
#: that records the original length.
MAX_LOGGED_VALUE_CHARS = 2048


def short_level(level_name: str) -> str:
    """Return the 4-char padded console name for a level name."""
    return _SHORT_LEVELS.get(
        level_name.strip().lower(), level_name.upper().ljust(4)[:4]
    )


def log_startup_banner(
    *,
    version: str,
    commit: str = "unknown",
    config_path: str,
    level: str,
    log_format: str,
    listen: str,
    providers: list[tuple[str, str | None, str]],
    enrichers: list[tuple[str, str | None, str]],
    ready_seconds: float | None = None,
    problems: list[str] | None = None,
) -> None:
    """Emit one startup INFO banner as one key=value line per param.

    Each param is a separate ``log.info(key=value)`` so every line carries a
    timestamp+level and is rendered by the active renderer. ``commit`` is the
    short build commit (``build_commit()``; ``"unknown"`` when unavailable).
    Problems appear as WARN lines inside the block before the final ``ready``
    line. No secrets; URLs already masked by callers.

    Each provider/enricher entry is ``(name, version, status)`` where ``version``
    may be ``None`` for built-ins / disabled entries. The banner prints
    ``provider=<name> <version> <status>`` and ``enricher=<name> <version> <status>``
    with a literal ``(disabled)`` appended when status is ``disabled``.
    """
    log = structlog.get_logger("subshim.startup")
    problems = problems or []

    entries: list[tuple[str, str]] = [
        ("version", version),
        ("commit", commit),
        ("config", config_path),
        ("level", level),
        ("format", log_format),
        ("listen", listen),
    ]
    for name, ver, status in providers:
        ver_part = f"{ver} " if ver is not None else ""
        entries.append(("provider", f"{name} {ver_part}{status}"))
    for name, ver, status in enrichers:
        ver_part = f"{ver} " if ver is not None else ""
        entries.append(("enricher", f"{name} {ver_part}{status}"))
    if not enrichers:
        entries.append(("enricher", "none"))

    for key, value in entries:
        log.info(key, value=value)

    for problem in problems:
        log.warning("startup_problem", problem=problem)

    if ready_seconds is not None:
        log.info("ready", value=f"{ready_seconds:.1f}s")


def route_third_party_loggers(
    *,
    general_level: int,
    component_levels: Mapping[str, int],
    suppress_names: Iterable[str],
    renderer: Any,
) -> None:
    """Route uvicorn/uvicorn.access/httpx/aiohttp/sqlalchemy through structlog.

    Adds a ProcessorFormatter handler (same chain as subshim) to each named
    stdlib logger, suppresses uvicorn's default ``INFO: 127.0.0.1`` access
    lines, and sets levels so only the configured minimum and above pass.
    ``uvicorn.error`` is reset alongside ``uvicorn``/``uvicorn.access`` so a
    level left on the child logger by an in-process uvicorn config (for
    example in tests) cannot hide its records.
    """
    formatter = ProcessorFormatter(
        foreign_pre_chain=_shared_processors({}),
        processors=[ProcessorFormatter.remove_processors_meta, renderer],
    )
    handler: logging.Handler = _SubshimStreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    handler.addFilter(_SuppressFilter(suppress_names))
    handler.addFilter(_LevelFilter(general_level, component_levels))

    for name in (
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "httpx",
        "httpx2",
        "aiohttp",
        "sqlalchemy",
    ):
        logger = logging.getLogger(name)
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
        logger.addHandler(handler)
        logger.setLevel(general_level)
        logger.propagate = False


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
_PARAM_KEY_SPAN_RE = re.compile(r"(?P<prefix>^|[?&\s])(?P<key>[^=&\s]+)=")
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

#: Console fields rendered in fixed positions, never emitted as key=value.
#: ``service`` (from ``extra_fields``) is excluded here so it appears in JSON
#: lines only, never in a console key=value tail (R3).
_CONSOLE_FIXED_FIELDS = frozenset({"event", "timestamp", "level", "logger", "service"})

#: Console-only labels for structured fields (R3/R5); JSON keeps the field
#: names unchanged.
_CONSOLE_FIELD_LABELS = {
    "duration_ms": "dur",
    "suppressed_repeats": "failed",
    "down_s": "after",
}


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
    # Env-resolved secrets (``*_FILE`` values) may not be in settings yet
    # (for example the yandex OAuth token read from a file): mask them too.
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name)
        if value:
            secrets.add(str(value))
    return sorted((s for s in secrets if s and s != "***"), key=len, reverse=True)


def _json_key_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    stack: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in "{[":
            stack.append(char)
            index += 1
            continue
        if char in "}]":
            if stack:
                stack.pop()
            index += 1
            continue
        if char != '"':
            index += 1
            continue
        start = index
        index += 1
        while index < len(text) and text[index] not in '"\r\n':
            index += 2 if text[index] == "\\" else 1
        if index >= len(text) or text[index] != '"':
            index = start + 1
            continue
        index += 1
        before = start - 1
        while before >= 0 and text[before].isspace():
            before -= 1
        after = index
        while after < len(text) and text[after].isspace():
            after += 1
        if (
            stack
            and stack[-1] == "{"
            and before >= 0
            and text[before] in "{,"
            and after < len(text)
            and text[after] == ":"
        ):
            spans.append((start, index))
    return spans


def _protected_key_spans(text: str) -> list[tuple[int, int]]:
    spans = _json_key_spans(text)
    spans.extend(match.span("key") for match in _PARAM_KEY_SPAN_RE.finditer(text))
    return spans


def _is_word_char(char: str) -> bool:
    return char == "_" or char.isalnum()


def _continues_identifier(text: str, index: int, step: int) -> bool:
    """Return True when ``text`` at ``index`` continues an identifier word.

    Identifier words use Unicode letters/digits and ``_``. Hyphen and dot also
    continue a word when they join it to another word character, so ``x-user``
    and ``user.name`` stay intact while trailing sentence punctuation such as
    ``user.`` or ``user,`` still delimits a standalone secret.
    """
    while 0 <= index < len(text) and text[index] in "-.":
        index += step
    if not 0 <= index < len(text):
        return False
    return _is_word_char(text[index])


def _replace_configured_secret(text: str, secret: str) -> str:
    pattern = re.compile(re.escape(secret))
    spans = _protected_key_spans(text)
    check_prefix = _is_word_char(secret[0])
    check_suffix = _is_word_char(secret[-1])

    def replace(match: re.Match[str]) -> str:
        start, end = match.span()
        if any(left <= start and end <= right for left, right in spans):
            return match.group(0)
        if check_prefix and start > 0 and _continues_identifier(text, start - 1, -1):
            return match.group(0)
        if check_suffix and end < len(text) and _continues_identifier(text, end, 1):
            return match.group(0)
        return "***"

    return pattern.sub(replace, text)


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
        redacted = _replace_configured_secret(redacted, secret)
    return redacted


def sanitize_url(url: str) -> str:
    """Return a log-safe URL with credential parameters masked (never full query)."""
    return redact_text(url)


def _console_url(url: str) -> str:
    """Truncate a URL for console lines: ``scheme://host[:port]/path`` (R3).

    The query is dropped entirely — the full query is never logged — and
    userinfo is masked. Non-absolute strings (for example bare paths) fall
    back to credential-masked text. JSON lines keep the masked full URL
    (existing field values are preserved there).
    """
    redacted = redact_text(url)
    try:
        parts = urllib.parse.urlsplit(redacted)
    except ValueError:
        return redacted
    if not parts.scheme:
        return redacted
    netloc = parts.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[-1]
    return f"{parts.scheme}://{netloc}{parts.path}"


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


def _truncate_log_text(text: str) -> str:
    if len(text) <= MAX_LOGGED_VALUE_CHARS:
        return text
    marker = f"...[truncated, original length {len(text)} chars]"
    keep = max(0, MAX_LOGGED_VALUE_CHARS - len(marker))
    return f"{text[:keep]}{marker}"


#: Events exempt from value truncation. The R6 ``startup_config`` DEBUG dump is
#: a masked effective-config JSON document whose parseability is part of its
#: existing contract, and it is not a provider payload.
_UNBOUNDED_EVENTS = frozenset({"startup_config"})


def _bound_log_value(value: Any) -> Any:
    if isinstance(value, str):
        return _truncate_log_text(value)
    if isinstance(value, (Mapping, list, tuple)):
        try:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            rendered = str(value)
        if len(rendered) <= MAX_LOGGED_VALUE_CHARS:
            return value
        return _truncate_log_text(rendered)
    return value


def _truncate_processor(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    """Bound every logged field value so raw payloads cannot flood logs."""
    if event_dict.get("event") in _UNBOUNDED_EVENTS:
        return event_dict
    for key in list(event_dict):
        event_dict[key] = _bound_log_value(event_dict[key])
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


def _local_timestamp_processor(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    """Local time ISO-8601 with ms; one tz per process (the process local tz)."""
    now = _dt.datetime.now()
    event_dict["timestamp"] = f"{now:%Y-%m-%d %H:%M:%S}.{now.microsecond // 1000:03d}"
    return event_dict


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def _ansi_scrub_processor(
    logger: WrappedLogger, method_name: str, event_dict: EventDict
) -> EventDict:
    """Strip ANSI escape sequences from string event values (F3)."""
    for key, value in list(event_dict.items()):
        if isinstance(value, str):
            event_dict[key] = _ANSI_RE.sub("", value)
    return event_dict


def _shared_processors(extra_fields: Mapping[str, str]) -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        _local_timestamp_processor,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        _merge_record_extras,
        _add_extra_fields(extra_fields),
        _ansi_scrub_processor,
        _redact_processor,
        _truncate_processor,
    ]


class _ConsoleRenderer:
    """Render one structlog event as an R3 console line (returns a string)."""

    def __init__(self, *, colors: bool) -> None:
        # Owner decision: ANSI colors are ALWAYS enabled (including non-TTY
        # docker logs / Portainer / filters); only NO_COLOR disables them.
        self._colors = colors and not _no_color()

    def __call__(
        self, logger: WrappedLogger, method_name: str, event_dict: EventDict
    ) -> str:
        timestamp = event_dict.pop("timestamp", "")
        level_name = str(event_dict.pop("level", "")).lower()
        level = short_level(level_name)
        logger_name = str(event_dict.pop("logger", ""))
        component = logger_name.rsplit(".", 1)[-1] if logger_name else ""
        message = str(event_dict.pop("event", "")).rstrip("\n")
        exc = event_dict.pop("exception", None)

        parts: list[str] = []
        for key in sorted(event_dict):
            if key in _CONSOLE_FIXED_FIELDS:
                continue
            if key == "suppressed_repeats" and "suppressing_repeats" in event_dict:
                # First-failure line: the suppressing_repeats=1 flag replaces
                # the JSON-compat suppressed_repeats=0 counter in console.
                continue
            value = event_dict[key]
            out_key = _CONSOLE_FIELD_LABELS.get(key, key)
            if key == "failed" and "suppressed_repeats" in event_dict:
                # R5: the JSON ``failed`` field is the total failed-observation
                # count; console renders it as ``failures`` so ``failed=`` can
                # carry the suppressed-repeat count.
                out_key = "failures"
            parts.append(f"{out_key}={_format_console_value(key, value)}")

        if self._colors:
            level = _colorize(level_name, level)
        line = f"{timestamp} {level} {component} {message}"
        if parts:
            line += f"  {' '.join(parts)}"

        if exc:
            # R4: the ERROR line carries the message and fields; the traceback
            # follows as raw lines (no key=value wrapper, not colored) so it
            # stays readable in console mode.
            line += "\n" + exc.rstrip("\n")
        return line


class _TracebackRenderer:
    """Render a JSON event as one line with the exception embedded inside (F1).

    The ``exception`` field is popped before serialising so the first line is
    a single JSON object, and the exception text is embedded inside the record
    as ``exception`` so every stdout line is valid JSON.
    """

    def __call__(
        self, logger: WrappedLogger, method_name: str, event_dict: EventDict
    ) -> str:
        exc = event_dict.pop("exception", None)
        line = json.dumps(event_dict, ensure_ascii=False)
        if exc:
            exc = exc.rstrip("\n")
            event_dict["exception"] = exc.replace("\n", " ")
            line = json.dumps(event_dict, ensure_ascii=False)
        return line


def _format_console_value(key: str, value: Any) -> str:
    """Format a single console ``key=value`` value (R3 quoting rules)."""
    # Durations render as ``7.7ms`` (one decimal); the key renders as ``dur``.
    if (
        key == "duration_ms"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        text = f"{float(value):.1f}ms"
    elif (
        key == "dur" and isinstance(value, (int, float)) and not isinstance(value, bool)
    ):
        text = f"{float(value):.1f}ms"
    elif (
        key == "down_s"
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        text = f"{float(value):g}s"
    elif key == "url" and isinstance(value, str):
        text = _console_url(value)
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        text = f"{value:.1f}"
    elif value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)
    return _quote_value(text)


def _quote_value(text: str) -> str:
    """Double-quote a value that contains spaces, =, & or quotes."""
    if any(ch in text for ch in ' =&"'):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _no_color() -> bool:
    return os.environ.get("NO_COLOR", "") != ""


def _colorize(level: str, text: str) -> str:
    """Wrap ``text`` (the 4-char level label) in the level's ANSI color."""
    codes = {
        "debug": "36",
        "dbg": "36",
        "info": "32",
        "warn": "33",
        "warning": "33",
        "err": "31",
        "error": "31",
        "crit": "1;31",
        "critical": "1;31",
    }
    code = codes.get(level.strip().lower())
    if code is None:
        return text
    return f"\x1b[{code}m{text}\x1b[0m"


class _SubshimStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Marker subclass that always writes to the current ``sys.stdout``."""

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


class _LevelFilter(logging.Filter):
    """Apply the general level plus per-component level overrides (R2)."""

    def __init__(self, general_level: int, component_levels: Mapping[str, int]) -> None:
        super().__init__()
        self._general = general_level
        self._components = dict(component_levels)

    def filter(self, record: logging.LogRecord) -> bool:
        name = record.name or ""
        component = name.rsplit(".", 1)[-1] if name else ""
        level = self._components.get(component, self._general)
        return record.levelno >= level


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
    general_level = _LEVELS.get(config.level.strip().lower(), logging.INFO)
    log_format = config.format.strip().lower()
    component_levels = {
        name: _LEVELS[level.strip().lower()]
        for name, level in config.component_levels.items()
    }
    min_level = min([general_level, *component_levels.values()])

    renderer: Processor
    if log_format == "console":
        renderer = _ConsoleRenderer(colors=True)
    else:
        renderer = _TracebackRenderer()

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
    handler.addFilter(_LevelFilter(general_level, component_levels))

    root = logging.getLogger()
    for existing in list(root.handlers):
        if isinstance(existing, _SubshimStreamHandler):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(min_level)
    logging.getLogger("subshim").setLevel(min_level)

    # Route third-party stdlib loggers (uvicorn, httpx, aiohttp, sqlalchemy)
    # through the same renderer + level filters so they share one output.
    route_third_party_loggers(
        general_level=general_level,
        component_levels=component_levels,
        suppress_names=config.suppress,
        renderer=renderer,
    )

    structlog.configure(
        processors=[*processors, ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
