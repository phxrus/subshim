"""Tests for the per-provider quality model and its common comparison."""

from __future__ import annotations

import pytest

from subshim.core.quality import TrackQuality, is_upgrade_candidate, quality_rank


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
