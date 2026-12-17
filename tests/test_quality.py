"""Tests for the per-provider quality model and the `library.min_quality` threshold."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from subshim.core.config import DEFAULT_MIN_QUALITY, Settings
from subshim.core.quality import (
    QUALITY_NAMES,
    TrackQuality,
    is_upgrade_candidate,
    quality_rank,
)

DOCS = Path(__file__).resolve().parents[1] / "docs" / "configuration.md"
MINIMAL: dict[str, Any] = {
    "upstreams": [{"name": "t", "type": "local", "default": True}],
    "clients": [{"username": "u", "password": "p"}],
}


def _settings(**overrides: Any) -> Settings:
    return Settings(**MINIMAL, **overrides, _env_file=None)  # type: ignore[call-arg]


def test_no_threshold_means_no_candidates() -> None:
    """An unset threshold never makes a below-default track a candidate."""
    below = TrackQuality(bitrate=128_000, codec="mp3", container="mp3")
    assert quality_rank("MP3_320") is not None
    assert is_upgrade_candidate(below, None) is False


@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        (TrackQuality(bitrate=320_000, codec="mp3", container="mp3"), False),
        (TrackQuality(bitrate=320_000, codec="flac", container="flac"), False),
        (TrackQuality(bitrate=128_000, codec="mp3", container="mp3"), True),
        (TrackQuality(bitrate=None, codec=None, container=None), False),
        (TrackQuality(codec="mp3"), False),
        (TrackQuality(container="mp3"), False),
    ],
    ids=[
        "at-threshold",
        "lossless",
        "below",
        "nothing-reported",
        "codec-only",
        "container-only",
    ],
)
def test_candidate_at_mp3_320(quality: TrackQuality, expected: bool) -> None:
    """Meets or exceeds is not a candidate; below is; unreported is not."""
    assert is_upgrade_candidate(quality, "MP3_320") is expected


def test_mp3_ladder_is_a_total_order_below_lossless() -> None:
    """The named qualities we see form one growing order ending in lossless."""
    ladder = ("MP3_128", "MP3_192", "MP3_256", "MP3_320")
    keys = [quality_rank(name) for name in ladder]
    ordered = [key for key in keys if key is not None]
    assert ordered == sorted(ordered) and len(set(ordered)) == len(ladder)
    lossless = quality_rank("LOSSLESS")
    assert lossless is not None and lossless > ordered[-1]
    assert quality_rank("AAC_256") == quality_rank("MP3_256")


def test_unknown_quality_name_is_not_the_worst() -> None:
    """An unknown name is not a candidate, not "worse than everything"."""
    unknown = TrackQuality(bitrate=64_000, codec="mp3")
    assert quality_rank("MP3_999") is None
    assert not is_upgrade_candidate(unknown, "MP3_999")


def test_provider_name_translates_into_the_shared_space() -> None:
    """A name-reporting provider lands on the same descriptor as a local file."""
    shared = TrackQuality(bitrate=320_000, codec="mp3")
    assert TrackQuality.from_quality_name("mp3_320").rank() == shared.rank()
    assert TrackQuality.from_quality_name("FLAC").is_lossless
    assert TrackQuality.from_quality_name("nope").rank() is None


def test_documentation_promises_what_the_code_ships() -> None:
    """The merged doc names the key and its default, and the code agrees."""
    doc = DOCS.read_text(encoding="utf-8")
    assert "library.min_quality" in doc
    assert f"`{DEFAULT_MIN_QUALITY}`" in doc
    assert DEFAULT_MIN_QUALITY in QUALITY_NAMES


def test_unset_threshold_yields_no_candidates() -> None:
    """Without the key, nothing is a candidate, even below the documented default."""
    below_default = TrackQuality(bitrate=128_000, codec="mp3", container="mp3")
    assert quality_rank(DEFAULT_MIN_QUALITY) is not None
    for settings in (_settings(), _settings(library={})):
        assert settings.library.min_quality is None
        assert (
            is_upgrade_candidate(below_default, settings.library.min_quality) is False
        )


def test_threshold_from_config_is_compared() -> None:
    """A configured threshold is read from config and compared in one place."""
    settings = _settings(library={"min_quality": "mp3_256"})
    threshold = settings.library.min_quality
    assert threshold == "MP3_256"
    assert is_upgrade_candidate(TrackQuality(bitrate=192_000, codec="mp3"), threshold)
    assert not is_upgrade_candidate(
        TrackQuality(bitrate=256_000, codec="mp3"), threshold
    )


def test_unknown_config_value_is_rejected_at_startup() -> None:
    """A typo in the key crashes with a clear message instead of silence."""
    with pytest.raises(ValueError, match="library.min_quality"):
        _settings(library={"min_quality": "MP3_999"})
