from __future__ import annotations

from typing import Any

from subshim.core.models import Album, Artist, Playlist, Quality, Track


def to_track(data: dict[str, Any], provider_id: str) -> Track:
    """Конвертировать Subsonic track в внутреннюю модель."""
    # Subsonic возвращает duration в секундах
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

    # Определяем качество по битрейту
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
        isrc=None,  # Subsonic не возвращает ISRC
        explicit=None,
        cover_url=data.get("coverArt"),
        bitrate=bitrate,
        codec=data.get("suffix"),
        downloaded_quality=quality,
    )


def to_album(data: dict[str, Any], provider_id: str) -> Album:
    """Конвертировать Subsonic album в внутреннюю модель."""
    songs = data.get("song", [])
    if songs:
        track_count = len(songs)
        duration = sum(int(s.get("duration", 0)) for s in songs)
    else:
        track_count = int(data.get("songCount", 0))
        duration = int(data.get("duration", 0))

    return Album(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        title=data.get("name", ""),
        artist=data.get("artist"),
        artist_id=(
            f"{provider_id}:{data['artistId']}" if data.get("artistId") else None
        ),
        year=int(data["year"]) if data.get("year") else None,
        genre=data.get("genre"),
        cover_url=data.get("coverArt"),
        track_count=track_count,
        duration_seconds=duration,
        tracks=[to_track(s, provider_id) for s in songs],
    )


def to_artist(data: dict[str, Any], provider_id: str) -> Artist:
    """Конвертировать Subsonic artist в внутреннюю модель."""
    albums = data.get("album", [])
    album_count = len(albums)

    # Подсчитываем треки через альбомы
    track_count = 0
    for album in albums:
        track_count += album.get("songCount", 0)

    return Artist(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        name=data.get("name", ""),
        cover_url=data.get("coverArt"),
        album_count=album_count,
        track_count=track_count,
    )


def to_playlist(data: dict[str, Any], provider_id: str) -> Playlist:
    """Конвертировать Subsonic playlist в внутреннюю модель."""
    return Playlist(
        id=f"{provider_id}:{data['id']}",
        provider=provider_id,
        name=data.get("name", ""),
        comment=data.get("comment"),
        owner=data.get("owner", ""),
        public=bool(data.get("public", False)),
        song_count=int(data.get("songCount", 0)),
        duration_seconds=int(data.get("duration", 0)),
        created=data.get("created"),
        changed=data.get("changed"),
        cover_url=data.get("coverArt"),
        entries=[to_track(s, provider_id) for s in data.get("entry", [])],
    )
