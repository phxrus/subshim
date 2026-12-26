"""Conformance tests for installed providers and enrichers.

The contract comes from the testkit (``subshim.testkit.plugin``): the
``provider_class`` fixture resolves the provider from its entry point and the
``check_*`` functions own the assertions, including the capability map, which
lives in core and is imported, never reimplemented here. This file wires real
construction: each provider is built the way the service builds it (a config
dict), and the checks run against the live instance with real ids.

Enrichers are resolved from the ``subshim.enrichers`` entry-point group and
run through the EnricherProvider checks (contract, ``enrich`` return type,
``requires_audio`` skip, optional idempotent ``close``). When no enrichers are
installed, the enricher cases are collected as skipped.

Run with ``uv run pytest -m conformance`` (or ``--conformance``).
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import inspect
import pathlib
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from subshim.core.provider import ProviderFeature
from subshim.providers.subsonic.api import SubsonicAPI
from subshim.testkit.plugin import (
    CAPABILITY_METHOD_MAP,
    _skip_when_transportless,
    check_capabilities,
    check_cover_art,
    check_delete,
    check_enricher_close,
    check_enricher_contract,
    check_enricher_enrich,
    check_enricher_requires_audio,
    check_get_track_idempotent,
    check_lossless_fallback,
    check_search,
    check_stream,
    check_write,
    enricher_class,
    provider_class,
)

pytestmark = pytest.mark.conformance

# Parametrize by the testkit fixture's name; importing the fixture registers it
# with pytest, which then resolves the name at runtime.
_PROVIDER_CLASS_FIXTURE = provider_class.__name__
_ENRICHER_CLASS_FIXTURE = enricher_class.__name__


def _installed_provider_names() -> list[str]:
    """Every installed ``subshim.providers`` entry point name, sorted for stable ids.

    Only entry point *names* are read here; classes are resolved lazily by the
    ``provider_class`` fixture, so collection never crashes on a provider whose
    code cannot be imported.
    """
    return sorted(
        ep.name for ep in importlib.metadata.entry_points(group="subshim.providers")
    )


# Providers under test: every installed ``subshim.providers`` entry point, so the
# suite exercises third-party providers (e.g. yandex) alongside the built-ins.
_PROVIDERS = _installed_provider_names()


def _installed_enricher_names() -> list[str]:
    """Every installed ``subshim.enrichers`` entry point name, sorted for stable ids.

    Only entry point *names* are read here; classes are resolved lazily by the
    ``enricher_class`` fixture, so collection never crashes on an enricher whose
    code cannot be imported.
    """
    return sorted(
        ep.name for ep in importlib.metadata.entry_points(group="subshim.enrichers")
    )


# Enrichers under test: every installed ``subshim.enrichers`` entry point.
_ENRICHERS = _installed_enricher_names()

# A query no fixture contains: search returning tracks for it would mean the
# provider (or its mocked transport) ignores the query, which would make the
# sentinel check below pass without testing anything.
_NO_SUCH_QUERY = "zzz-not-in-any-fixture"

# Every declared capability is classified once. A _MUST_ANSWER capability must
# answer for the data this file provides (real ids, a sentinel query the fixture
# contains) -- the Yandex get_album case. A _MAY_BE_EMPTY one may legitimately
# answer None or []: cover art missing from a release, no playlists.
_MUST_ANSWER: frozenset[ProviderFeature] = frozenset(
    {
        ProviderFeature.SEARCH,
        ProviderFeature.GET_TRACK,
        ProviderFeature.GET_ALBUM,
        ProviderFeature.GET_ARTIST,
        ProviderFeature.STREAM,
        ProviderFeature.LIBRARY_TRACKS,
    }
)

_MAY_BE_EMPTY: frozenset[ProviderFeature] = frozenset(
    {
        ProviderFeature.COVER_ART,
        ProviderFeature.LYRICS,
        ProviderFeature.PLAYLISTS,
        ProviderFeature.STARRED,
        ProviderFeature.SEARCH_OFFSETS,
        ProviderFeature.ALBUM_LIST_BY_YEAR,
    }
)

# Action capabilities answer by returning or by not raising, so the answer
# sweep cannot probe them: their effects are proven by dedicated checks below
# (ADR-0014). STARRED spans both classes: get_starred is a read probe that may
# return an empty list, while star/unstar are actions the suite must not call
# against a live upstream without a transport/fixture, so STARRED is kept out of
# the answer sweep entirely.
_ACTION: frozenset[ProviderFeature] = frozenset(
    {
        ProviderFeature.WRITE,
        ProviderFeature.DELETE,
        ProviderFeature.STARRED,
        ProviderFeature.RATINGS,
    }
)


def _answers(value: Any) -> bool:
    """True when the answer carries data; False for a stub's empty answer."""
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return value is not None


async def _resolve(awaitable: Awaitable[Any]) -> Any:
    """Drive an awaitable to completion so a broken method surfaces here."""
    return await awaitable


@dataclass
class _ProviderUnderTest:
    """A constructed provider plus the real ids its methods accept."""

    provider_class: Any
    provider: Any
    track_id: str
    cover_id: str
    # Sample arguments per method name, keyed the way CAPABILITY_METHOD_MAP keys
    # methods: the map itself still comes from the testkit.
    method_args: dict[str, tuple[Any, ...]] = field(default_factory=dict)


# --- Real construction -----------------------------------------------------


def _make_local_provider(provider_class: Any, root: pathlib.Path) -> Any:
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album2").mkdir(parents=True)
    (root / "Artist" / "Album" / "01 Track A.mp3").write_bytes(b"\x00" * 1024)
    (root / "Artist" / "Album" / "02 Track B.mp3").write_bytes(b"\x01" * 512)
    (root / "Artist" / "Album2" / "03 Track C.flac").write_bytes(b"\x02" * 256)
    (root / "Artist" / "Album" / "cover.jpg").write_bytes(b"cover-bytes")
    return provider_class({"url": str(root)})


_SONG: dict[str, Any] = {
    "id": "track-1",
    "title": "Test Track",
    "artist": "Test Artist",
    "album": "Test Album",
    "duration": 180,
    "track": 1,
    "year": 2020,
    "bitRate": 320,
    "size": 123456,
    "suffix": "mp3",
    "coverArt": "album-1",
}


def _subsonic_handler(request: httpx.Request) -> httpx.Response:
    """Serve canned Subsonic responses; no network.

    search3 answers only for a query that mentions the canned track, so the
    sentinel check below is query-sensitive exactly like the real upstream.
    """
    endpoint = request.url.path.rsplit("/", 1)[-1]
    if endpoint == "search3":
        query = request.url.params.get("query", "").lower()
        songs = [_SONG] if "track" in query else []
        return httpx.Response(
            200, json={"subsonic-response": {"status": "ok", "song": songs}}
        )
    if endpoint in ("getSong", "getTrack"):
        key = "song" if endpoint == "getSong" else "track"
        return httpx.Response(
            200, json={"subsonic-response": {"status": "ok", key: _SONG}}
        )
    if endpoint == "stream":
        return httpx.Response(
            200,
            content=b"\x00" * 64,
            headers={"Content-Type": "audio/mpeg", "Content-Length": "64"},
        )
    if endpoint == "getCoverArt":
        return httpx.Response(200, content=b"cover-bytes")
    if endpoint == "getAlbum":
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "album": {
                        "id": "album-1",
                        "name": "Test Album",
                        "artist": "Test Artist",
                        "songCount": 1,
                        "duration": 180,
                    },
                }
            },
        )
    if endpoint == "getAlbumList2":
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "albumList2": {
                        "album": [
                            {
                                "id": "album-1",
                                "name": "Test Album",
                                "artist": "Test Artist",
                                "songCount": 1,
                                "duration": 180,
                            }
                        ]
                    },
                }
            },
        )
    if endpoint == "getArtist":
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "artist": {"id": "artist-1", "name": "Test Artist"},
                }
            },
        )
    if endpoint == "getPlaylists":
        return httpx.Response(
            200,
            json={"subsonic-response": {"status": "ok", "playlists": {"playlist": []}}},
        )
    if endpoint == "getPlaylist":
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "playlist": {"id": "playlist-1", "name": "Test", "song": []},
                }
            },
        )
    return httpx.Response(404, text="not found")


class _MockedSubsonicAPI(SubsonicAPI):
    """Real SubsonicAPI with the HTTP transport swapped for a MockTransport."""

    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        salt: str | None = None,
        verify: bool = True,
        ca_bundle: str = "",
    ) -> None:
        super().__init__(
            url,
            username,
            password,
            token,
            salt,
            verify=verify,
            ca_bundle=ca_bundle,
        )
        self._client = httpx.AsyncClient(
            transport=httpx.MockTransport(_subsonic_handler),
            base_url=self.base_url,
        )


def _make_subsonic_provider(
    provider_class: Any, monkeypatch: pytest.MonkeyPatch
) -> Any:
    monkeypatch.setattr(
        "subshim.providers.subsonic.provider.SubsonicAPI", _MockedSubsonicAPI
    )
    return provider_class({"url": "https://upstream.example"})


@pytest.fixture
def provider(
    provider_class: Any, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    """Construct the provider under test with real configuration."""
    if provider_class.id == "local":
        return _ProviderUnderTest(
            provider_class=provider_class,
            provider=_make_local_provider(provider_class, tmp_path / "music"),
            track_id="Artist/Album/01 Track A.mp3",
            cover_id="Artist/Album",
            method_args={
                "search": ("Track",),
                "get_track": ("Artist/Album/02 Track B.mp3",),
                "get_album": ("Artist/Album",),
                "get_artist": ("Artist",),
                "open_stream": ("Artist/Album/01 Track A.mp3",),
                "get_cover": ("Artist/Album",),
                "get_all_artists": (),
                "get_lyrics": ("Artist/Album/01 Track A.mp3",),
                "search_page": ("Track",),
                "get_album_list_by_year": (),
            },
        )
    if provider_class.id == "subsonic_upstream":
        return _ProviderUnderTest(
            provider_class=provider_class,
            provider=_make_subsonic_provider(provider_class, monkeypatch),
            track_id="track-1",
            cover_id="album-1",
            method_args={
                "search": ("Track",),
                "get_track": ("track-1",),
                "get_album": ("album-1",),
                "get_artist": ("artist-1",),
                "open_stream": ("track-1",),
                "get_cover": ("album-1",),
                "get_playlists": (),
                "get_playlist": ("playlist-1",),
                "get_lyrics": ("track-1",),
                "search_page": ("Track",),
                "get_album_list_by_year": (),
            },
        )
    # Generic construction for any other installed provider (e.g. yandex).
    # Built with an empty config the way the service builds providers; the
    # provider must not raise at construction with no credentials.
    name = getattr(provider_class, "id", provider_class.__name__)
    try:
        provider_instance = provider_class({})
    except Exception as exc:  # noqa: BLE001 - surface per-provider, not a crash
        pytest.fail(
            f"provider fixture: could not construct {name!r} from an empty "
            f"config: {type(exc).__name__}: {exc}"
        )
    return _ProviderUnderTest(
        provider_class=provider_class,
        provider=provider_instance,
        track_id="",
        cover_id="",
        method_args={
            "search": ("Track",),
            "get_track": ("track-1",),
            "get_album": ("album-1",),
            "get_artist": ("artist-1",),
            "open_stream": ("track-1",),
            "get_cover": ("album-1",),
            "get_all_artists": (),
            "get_lyrics": ("track-1",),
            "search_page": ("Track",),
            "get_album_list_by_year": (),
        },
    )


# --- The contract checks ---------------------------------------------------


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_capabilities(provider_class: Any) -> None:
    """capabilities is a frozenset and every declared capability maps to a method
    defined on the provider class."""
    check_capabilities(provider_class)


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_search(provider_class: Any, provider: _ProviderUnderTest) -> None:
    """search runs against the live provider and returns list[Track] with
    non-empty id and provider."""
    check_search(provider_class, instance=provider.provider, query="Track", limit=10)


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_get_track_idempotent(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """get_track on a real id is idempotent."""
    check_get_track_idempotent(
        provider_class, instance=provider.provider, track_id=provider.track_id
    )


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_open_stream(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """open_stream on a real id returns an async iterator."""
    check_stream(provider_class, instance=provider.provider, track_id=provider.track_id)


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_lossless_fallback(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """Quality.LOSSLESS is a request: open_stream(quality=LOSSLESS) returns a
    non-empty content_type instead of raising. Local (filesystem) has no FLAC
    for this id so it falls back to audio/mpeg; mocked subsonic answers
    audio/mpeg. Both exercise the fallback path without raising."""
    check_lossless_fallback(
        provider_class,
        instance=provider.provider,
        track_id=provider.track_id,
    )


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_cover_art(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """get_cover on a real id returns bytes or None."""
    check_cover_art(
        provider_class, instance=provider.provider, cover_id=provider.cover_id
    )


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_search_sentinel_is_query_sensitive(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """The sentinel query the sweep uses must actually select data: it finds the
    fixture's tracks, and a query no fixture contains finds none. Without the
    second half a provider that ignores the query would pass the sweep's SEARCH
    check without searching."""
    _skip_when_transportless(
        provider_class.id, "search", provider_class, provider.provider
    )
    (sentinel,) = provider.method_args["search"]
    hits = asyncio.run(_resolve(provider.provider.search(sentinel, limit=10)))
    misses = asyncio.run(_resolve(provider.provider.search(_NO_SUCH_QUERY, limit=10)))
    assert hits, f"{provider_class.id}: sentinel query {sentinel!r} found nothing"
    assert not misses, (
        f"{provider_class.id}: query {_NO_SUCH_QUERY!r} returned "
        f"{len(misses)} track(s), so search ignores the query"
    )


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_declared_capabilities(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """Every declared capability is served by its mapped method on the live
    instance, with the data this file provides."""
    if getattr(provider_class, "transport", None) is None:
        pytest.skip(
            f"{provider_class.id}: declared capabilities sweep skipped: "
            f"{provider_class.id} declares no transport; remote providers are "
            "judged only through a provider-supplied transport or recorded "
            "responses, so the sweep skips rather than call the live service "
            "with an empty config (W2)"
        )
    capabilities = provider.provider.capabilities
    unclassified = capabilities - _MUST_ANSWER - _MAY_BE_EMPTY - _ACTION
    assert not unclassified, (
        f"{provider_class.id}: unclassified capabilities "
        f"{sorted(capability.value for capability in unclassified)}"
    )
    for capability in sorted(capabilities - _ACTION, key=lambda item: item.value):
        method_names = CAPABILITY_METHOD_MAP[capability]
        assert method_names, capability.value
        for method_name in method_names:
            method = getattr(provider.provider, method_name)
            try:
                result = method(*provider.method_args.get(method_name, ()))
                if inspect.isawaitable(result):
                    value: Any = asyncio.run(_resolve(result))
                else:
                    value = result
            except Exception as exc:
                pytest.fail(
                    f"{provider_class.id}: declared capability {capability.value} "
                    f"raised {type(exc).__name__} through mapped method "
                    f"{method_name!r}: {exc}"
                )
            if capability in _MUST_ANSWER:
                assert _answers(value), (
                    f"{provider_class.id}: declares capability {capability.value} "
                    f"but the mapped method {method_name!r} answered {value!r} for a "
                    f"real id or query, which is a stub, not an empty result"
                )


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_write(provider_class: Any, provider: _ProviderUnderTest) -> None:
    """A declared WRITE replaces bytes that read back through the provider."""
    if ProviderFeature.WRITE not in provider.provider.capabilities:
        pytest.skip(f"{provider_class.id}: WRITE is not declared")
    check_write(provider_class, instance=provider.provider, track_id=provider.track_id)


@pytest.mark.parametrize(
    _PROVIDER_CLASS_FIXTURE, _PROVIDERS, indirect=True, ids=_PROVIDERS
)
def test_conformance_delete(provider_class: Any, provider: _ProviderUnderTest) -> None:
    """A declared DELETE removes the track from the listing, twice over."""
    if ProviderFeature.DELETE not in provider.provider.capabilities:
        pytest.skip(f"{provider_class.id}: DELETE is not declared")
    check_delete(
        provider_class,
        instance=provider.provider,
        track_id=provider.track_id,
        # An empty query matches every track: the provider's own listing.
        list_tracks=lambda: provider.provider.search("", limit=10_000),
    )


# --- Enricher contract checks --------------------------------------------- #


@pytest.mark.parametrize(
    _ENRICHER_CLASS_FIXTURE, _ENRICHERS, indirect=True, ids=_ENRICHERS
)
def test_conformance_enricher_contract(enricher_class: Any) -> None:
    """Entry point resolves to an EnricherProvider subclass with non-empty
    id/name, int priority, and capabilities subset of ENRICHER_FEATURES whose
    mapped methods exist."""
    check_enricher_contract(enricher_class)


@pytest.mark.parametrize(
    _ENRICHER_CLASS_FIXTURE, _ENRICHERS, indirect=True, ids=_ENRICHERS
)
def test_conformance_enricher_enrich(enricher_class: Any) -> None:
    """enrich(track, audio=...) returns MetadataPatch."""
    check_enricher_enrich(enricher_class)


@pytest.mark.parametrize(
    _ENRICHER_CLASS_FIXTURE, _ENRICHERS, indirect=True, ids=_ENRICHERS
)
def test_conformance_enricher_requires_audio(enricher_class: Any) -> None:
    """requires_audio=True is skipped by core when no AudioSource is available."""
    check_enricher_requires_audio(enricher_class)


@pytest.mark.parametrize(
    _ENRICHER_CLASS_FIXTURE, _ENRICHERS, indirect=True, ids=_ENRICHERS
)
def test_conformance_enricher_close(enricher_class: Any) -> None:
    """close() is optional and idempotent (calling it twice never raises)."""
    check_enricher_close(enricher_class)
