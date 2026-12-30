"""Shared date normalization and fallback rules for Subsonic objects."""

from __future__ import annotations

from datetime import UTC, date, datetime

FALLBACK_DATETIME = "1970-01-01T00:00:00Z"


def _format_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    else:
        value = value.astimezone(UTC)
    text = value.isoformat()
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


def normalize_iso_datetime(value: object) -> str | None:
    """Return *value* as an ISO 8601 UTC timestamp, or None when invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return _format_utc(value)
    if isinstance(value, date):
        return f"{value.isoformat()}T00:00:00Z"
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _format_utc(parsed)


def iso_from_year(year: object) -> str:
    """Return January 1 midnight UTC for a valid year, else the fixed fallback."""
    parsed: int | None = None
    if isinstance(year, bool):
        parsed = None
    elif isinstance(year, int):
        parsed = year
    elif isinstance(year, str) and year.strip().isdigit():
        parsed = int(year.strip())
    if parsed is None or not 1 <= parsed <= 9999:
        return FALLBACK_DATETIME
    return f"{parsed:04d}-01-01T00:00:00Z"


year_to_iso = iso_from_year


def iso_created(
    created: object = None,
    year: object = None,
    *,
    downloaded_at: object = None,
    added_at: object = None,
    changed: object = None,
) -> str:
    """Resolve an always-present created timestamp deterministically."""
    for candidate in (created, downloaded_at, added_at, changed):
        normalized = normalize_iso_datetime(candidate)
        if normalized is not None:
            return normalized
    return iso_from_year(year)


def playlist_dates(
    created: object,
    changed: object,
    *,
    year: object = None,
    downloaded_at: object = None,
    added_at: object = None,
) -> tuple[str, str]:
    """Resolve required playlist ``created`` and ``changed`` timestamps."""
    resolved_created = iso_created(
        created,
        year,
        downloaded_at=downloaded_at,
        added_at=added_at,
        changed=changed,
    )
    resolved_changed = normalize_iso_datetime(changed) or resolved_created
    return resolved_created, resolved_changed
