"""Allowlists for read-only provider metadata operations.

Shared module for cross-cutting metadata resilience features: B4 in-flight
coalescing uses ``SINGLEFLIGHT_OPERATIONS``, and the B3 negative TTL cache
uses ``NEGATIVE_CACHE_OPERATIONS`` without duplicating the list.

Only pure metadata reads belong here. Stream/download payloads, cover art
bytes, writes, authentication and other side-effecting or resource-opening
operations are deliberately excluded.
"""

from __future__ import annotations

_METADATA_OPERATIONS = frozenset(
    {
        "search",
        "search_all",
        "search_page",
        "get_all_artists",
        "get_track",
        "get_album",
        "get_artist",
        "get_album_list",
        "get_album_list_by_year",
        "get_random_songs",
        "get_songs_by_genre",
        "get_similar_songs",
        "get_playlists",
        "get_playlist",
        "get_lyrics",
        "get_starred",
        "get_starred_all",
        "get_library_last_modified",
    }
)

# Operations whose concurrent identical calls may be coalesced (B4).
SINGLEFLIGHT_OPERATIONS: frozenset[str] = frozenset(_METADATA_OPERATIONS)

# Operations whose misses may be negatively cached (B3).
NEGATIVE_CACHE_OPERATIONS: frozenset[str] = frozenset(_METADATA_OPERATIONS)
