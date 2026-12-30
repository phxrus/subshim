from __future__ import annotations

from typing import Any

from subshim.core.dates import normalize_iso_datetime
from subshim.core.models import Album, Artist, Playlist, Quality, Track


def _string_list(value: Any) -> list[str] | None:
    """Return a list of strings when the upstream value is a list."""
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]


def _cover_art(provider_id: str, raw: str | None) -> str | None:
    """Prefix a raw upstream cover ID so getCoverArt routes to this provider."""
    if not raw:
        return None
    return raw if raw.startswith(f"{provider_id}:") else f"{provider_id}:{raw}"


def _date_field(data: dict[str, Any], *keys: str) -> str | None:
    """Return the first valid ISO timestamp among the upstream field names."""
    for key in keys:
        normalized = normalize_iso_datetime(data.get(key))
        if normalized is not None:
            return normalized
    return None


def to_track(data: dict[str, Any], provider_id: str) -> Track:
    """Convert a Subsonic track to the internal model."""
    # Subsonic returns duration in seconds
    duration = data.get("duration")
    if duration:
        duration = int(duration)

    track_number = data.get("track")
    if track_number:
        track_number = int(track_number)

    year = data.get("year")
    if year:
        year = int(year)

    bitrate = data.get("bitRate")
    if bitrate:
        bitrate = int(bitrate)

    size = data.get("size")
    if size:
        size = int(size)

    # Derive the quality from the bitrate
    quality = Quality.UNKNOWN
    if bitrate:
        if bitrate >= 1411:
            quality = Quality.LOSSLESS
        elif bitrate >= 320:
            quality = Quality.HIGH
        elif bitrate >= 160:
            quality = Quality.MEDIUM
        else:
            quality = Quality.LOW

    return Track(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        title=data.get("title", ""),
        artist=data.get("artist", ""),
        album=data.get("album"),
        album_artist=data.get("albumArtist"),
        album_id=data.get("albumId"),
        artist_id=data.get("artistId"),
        duration_seconds=duration,
        track_number=track_number,
        year=year,
        genre=data.get("genre"),
        isrc=None,  # Subsonic does not return ISRC
        explicit=None,
        cover_url=_cover_art(provider_id, data.get("coverArt")),
        bitrate=bitrate,
        codec=data.get("suffix"),
        downloaded_quality=quality,
    )


def to_album(data: dict[str, Any], provider_id: str) -> Album:
    """Convert a Subsonic album to the internal model."""
    songs = data.get("song", [])
    if songs:
        track_count = len(songs)
        duration = sum(int(s.get("duration", 0)) for s in songs)
    else:
        track_count = int(data.get("songCount", 0))
        duration = int(data.get("duration", 0))

    year = int(data["year"]) if data.get("year") else None
    return Album(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        title=data.get("name", ""),
        artist=data.get("artist"),
        artist_id=(
            f"{provider_id}:{data['artistId']}" if data.get("artistId") else None
        ),
        year=year,
        genre=data.get("genre"),
        cover_url=_cover_art(provider_id, data.get("coverArt")),
        track_count=track_count,
        duration_seconds=duration,
        created=_date_field(data, "created"),
        changed=_date_field(data, "changed"),
        downloaded_at=_date_field(data, "downloaded_at", "downloadedAt"),
        added_at=_date_field(data, "added_at", "addedAt"),
        tracks=[to_track(s, provider_id) for s in songs],
    )


def to_artist(data: dict[str, Any], provider_id: str) -> Artist:
    """Convert a Subsonic artist to the internal model."""
    raw_albums = data.get("album", [])
    if not isinstance(raw_albums, list):
        raw_albums = []
    albums = [
        to_album(album, provider_id) for album in raw_albums if isinstance(album, dict)
    ]
    raw_album_count = data.get("albumCount")
    if raw_album_count is not None:
        try:
            album_count = int(raw_album_count)
        except (TypeError, ValueError):
            album_count = len(albums)
    else:
        album_count = len(albums)
    track_count = sum(album.track_count for album in albums)

    return Artist(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        name=data.get("name", ""),
        cover_url=_cover_art(provider_id, data.get("coverArt")),
        album_count=album_count,
        track_count=track_count,
        albums=albums,
        roles=_string_list(data.get("roles")),
        sort_name=data.get("sortName") or None,
        musicbrainz_id=data.get("musicBrainzId") or None,
        artist_image_url=data.get("artistImageUrl") or None,
        created=_date_field(data, "created"),
        changed=_date_field(data, "changed"),
        downloaded_at=_date_field(data, "downloaded_at", "downloadedAt"),
        added_at=_date_field(data, "added_at", "addedAt"),
    )


def to_playlist(data: dict[str, Any], provider_id: str) -> Playlist:
    """Convert a Subsonic playlist to the internal model."""
    return Playlist(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        name=data.get("name", ""),
        comment=data.get("comment"),
        owner=data.get("owner", ""),
        public=bool(data.get("public", False)),
        song_count=int(data.get("songCount", 0)),
        duration_seconds=int(data.get("duration", 0)),
        created=_date_field(data, "created"),
        changed=_date_field(data, "changed"),
        downloaded_at=_date_field(data, "downloaded_at", "downloadedAt"),
        added_at=_date_field(data, "added_at", "addedAt"),
        cover_url=_cover_art(provider_id, data.get("coverArt")),
        entries=[to_track(s, provider_id) for s in data.get("entry", [])],
    )
