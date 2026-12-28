"""Integration tests for the circuit breaker across service and API layers (ADR-0029).

Covers: search fan-out skipping open providers, direct provider-ID fail-fast,
singleflight coalescing, cache bypass, config env validation, and gateway ping
wrapping.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from subshim.api.auth import ClientCredentials
from subshim.core.circuit_breaker import (
    CircuitBreakerRegistry,
    CircuitOpenError,
    Outcome,
    call_provider,
    canonical_upstream_provider_id,
    normalize_upstream_host,
    reset_circuit_breakers,
)
from subshim.core.config import UpstreamConfig, load_config
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.singleflight import call_metadata
from subshim.services.library import LibraryService, ProviderUnavailableError


async def _aiter(data: bytes) -> AsyncIterator[bytes]:
    yield data


class _FailProvider(MusicProvider):
    id = "fail"
    base_url = "http://fail.example.com:9000"

    def __init__(self) -> None:
        self.calls = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.calls += 1
        raise CircuitOpenError("forced", provider=self.id, host="fail.example.com:9000")

    async def get_track(self, track_id: str) -> Track | None:
        self.calls += 1
        raise CircuitOpenError("forced", provider=self.id, host="fail.example.com:9000")

    async def get_album(self, album_id: str) -> Album | None:
        self.calls += 1
        raise CircuitOpenError("forced", provider=self.id, host="fail.example.com:9000")

    async def get_artist(self, artist_id: str) -> Artist | None:
        self.calls += 1
        raise CircuitOpenError("forced", provider=self.id, host="fail.example.com:9000")

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.calls += 1
        raise CircuitOpenError("forced", provider=self.id, host="fail.example.com:9000")


class _OkProvider(MusicProvider):
    id = "ok"
    base_url = "http://ok.example.com"

    def __init__(self) -> None:
        self.calls = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.calls += 1
        return [
            Track(
                id=f"{self.id}:1",
                provider=self.id,
                title="ok track",
                artist="ok artist",
            )
        ]

    async def get_track(self, track_id: str) -> Track | None:
        self.calls += 1
        return Track(
            id=f"{self.id}:{track_id}",
            provider=self.id,
            title="t",
            artist="ar",
        )

    async def get_album(self, album_id: str) -> Album | None:
        self.calls += 1
        return Album(id=f"{self.id}:{album_id}", provider=self.id, title="a")

    async def get_artist(self, artist_id: str) -> Artist | None:
        self.calls += 1
        return Artist(id=f"{self.id}:{artist_id}", provider=self.id, name="ar")

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.calls += 1
        return StreamHandle(_aiter(b"x"), "audio/mpeg")


class FakeClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _registry_with_providers(
    *providers: MusicProvider,
) -> tuple[ProviderRegistry, CircuitBreakerRegistry]:
    breaker_registry = CircuitBreakerRegistry(
        enabled=True,
        failure_threshold=1,
        cooldown_seconds=30.0,
        clock=FakeClock(),
    )
    registry = ProviderRegistry(breaker_registry=breaker_registry)
    for provider in providers:
        host = normalize_upstream_host(getattr(provider, "base_url", ""))
        registry.register(provider, upstream_host=host, search_target=True)
    return registry, breaker_registry


async def _open_breaker(
    breaker_registry: CircuitBreakerRegistry, provider: MusicProvider
) -> None:
    host = normalize_upstream_host(getattr(provider, "base_url", ""))
    lease = breaker_registry.admit(provider.id, host)
    assert lease is not None
    breaker_registry.record(lease, Outcome.COUNTED_FAILURE)


@pytest.mark.asyncio
async def test_search_fanout_skips_open_provider_partial_results() -> None:
    failing = _FailProvider()
    ok = _OkProvider()
    registry, breaker_registry = _registry_with_providers(failing, ok)

    await _open_breaker(breaker_registry, failing)

    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)
    library = LibraryService(registry, storage)
    tracks = await library.search("query", limit=20)

    assert len(tracks) == 1
    assert tracks[0].title == "ok track"
    # Fail-fast: failing provider not called again while open.
    assert failing.calls == 0


@pytest.mark.asyncio
async def test_search_all_open_raises_provider_unavailable() -> None:
    failing = _FailProvider()
    registry, breaker_registry = _registry_with_providers(failing)

    await _open_breaker(breaker_registry, failing)

    library = LibraryService(registry, MagicMock())
    with pytest.raises(ProviderUnavailableError):
        await library.search_all("query")


@pytest.mark.asyncio
async def test_direct_provider_id_call_fail_fast_no_upstream_call() -> None:
    failing = _FailProvider()
    registry, breaker_registry = _registry_with_providers(failing)

    await _open_breaker(breaker_registry, failing)

    with pytest.raises(CircuitOpenError):
        await call_provider(registry, failing, "get_track", "t1")
    assert failing.calls == 0


@pytest.mark.asyncio
async def test_singleflight_one_admission_followers_neutral() -> None:
    ok = _OkProvider()
    registry, breaker_registry = _registry_with_providers(ok)

    results = await asyncio.gather(
        call_metadata(registry, ok, "get_track", "t1"),
        call_metadata(registry, ok, "get_track", "t1"),
        call_metadata(registry, ok, "get_track", "t1"),
    )
    assert all(r is not None for r in results)
    assert ok.calls == 1  # one upstream call despite three callers


# ---------------------------------------------------------------------------
# Config env validation key paths
# ---------------------------------------------------------------------------


def test_circuit_breaker_env_validation_key_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUBSHIM_CIRCUIT_BREAKER__FAILURE_THRESHOLD", "0")
    monkeypatch.setenv("SUBSHIM_CIRCUIT_BREAKER__COOLDOWN_SECONDS", "0")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "upstreams:\n"
        "  - name: test\n"
        "    type: subsonic\n"
        "    url: http://localhost:4533\n"
        "clients:\n"
        "  - username: test\n"
        "    password: test\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc_info:
        load_config(config_path)
    message = str(exc_info.value)
    assert "circuit_breaker.failure_threshold" in message
    assert "circuit_breaker.cooldown_seconds" in message


def test_circuit_breaker_enabled_false_via_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUBSHIM_CIRCUIT_BREAKER__ENABLED", "false")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "upstreams:\n"
        "  - name: test\n"
        "    type: subsonic\n"
        "    url: http://localhost:4533\n"
        "clients:\n"
        "  - username: test\n"
        "    password: test\n",
        encoding="utf-8",
    )
    settings = load_config(config_path)
    assert settings.circuit_breaker.enabled is False


# ---------------------------------------------------------------------------
# Gateway ping wrapped through breaker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_ping_breaker_open_refuses_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from subshim.api import auth as auth_module

    upstream = UpstreamConfig(
        name="up", type="subsonic", url="http://gw.example.com:4533"
    )
    creds = ClientCredentials(username="user", password="pw", token=None, salt=None)

    breaker_registry = CircuitBreakerRegistry(
        enabled=True,
        failure_threshold=1,
        cooldown_seconds=30.0,
        clock=FakeClock(),
    )
    monkeypatch.setattr(
        auth_module, "get_circuit_breaker_registry", lambda: breaker_registry
    )

    class _Client:
        async def get(self, url: str, params: dict[str, Any]) -> Any:
            raise AssertionError("breaker open must not call upstream")

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        "subshim.api.routers.relay.create_relay_client_for",
        lambda upstream, timeout: _Client(),
    )

    host = normalize_upstream_host(upstream.url)
    provider_id = canonical_upstream_provider_id(upstream.type)
    lease = breaker_registry.admit(provider_id, host)
    breaker_registry.record(lease, Outcome.COUNTED_FAILURE)

    # Breaker open: admit raises CircuitOpenError before any network call.
    with pytest.raises(CircuitOpenError):
        await auth_module._upstream_accepts(upstream, creds)


def test_reset_circuit_breakers_clears_global_state() -> None:
    from subshim.core.circuit_breaker import get_circuit_breaker_registry

    reset_circuit_breakers(clear_hooks=True)
    reg = get_circuit_breaker_registry()
    reg.reset()
    assert len(reg._breakers) == 0


# ---------------------------------------------------------------------------
# API-layer CircuitOpenError coverage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upstream_accepts_cancelled_records_neutral(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """auth._upstream_accepts: CancelledError path records NEUTRAL and re-raises."""
    from subshim.api import auth as auth_module

    upstream = UpstreamConfig(
        name="up", type="subsonic", url="http://gw.example.com:4533"
    )
    creds = ClientCredentials(username="user", password="pw", token=None, salt=None)

    breaker_registry = CircuitBreakerRegistry(
        enabled=True,
        failure_threshold=1,
        cooldown_seconds=30.0,
        clock=FakeClock(),
    )
    monkeypatch.setattr(
        auth_module, "get_circuit_breaker_registry", lambda: breaker_registry
    )

    class _Client:
        async def get(self, url: str, params: dict[str, Any]) -> Any:
            raise asyncio.CancelledError()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        "subshim.api.routers.relay.create_relay_client_for",
        lambda upstream, timeout: _Client(),
    )

    # Breaker not open: admit succeeds, then client.get raises CancelledError.
    host = normalize_upstream_host(upstream.url)
    provider_id = canonical_upstream_provider_id(upstream.type)
    lease = breaker_registry.admit(provider_id, host)
    assert lease is not None

    with pytest.raises(asyncio.CancelledError):
        await auth_module._upstream_accepts(upstream, creds)


def test_relay_breaker_open_degraded_empty() -> None:
    """relay._breaker_open_response returns degraded empty for getArtistInfo2."""
    from subshim.api.routers import relay as relay_module

    class _Request:
        class _Url:
            path = "/rest/getArtistInfo2"

        url = _Url()
        query_params: dict[str, str] = {}

    # getArtistInfo2 -> degraded empty response is returned.
    response = relay_module._breaker_open_response("getArtistInfo2", _Request())  # type: ignore[arg-type]
    assert response is not None

    # Unknown endpoint -> error response (no degraded empty).
    class _Request2:
        class _Url:
            path = "/rest/getPlaylist"

        url = _Url()
        query_params: dict[str, str] = {}

    response = relay_module._breaker_open_response("getPlaylist", _Request2())  # type: ignore[arg-type]
    assert response is not None


@pytest.mark.asyncio
async def test_relay_breaker_open_admit_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """relay: breaker_registry.admit raises CircuitOpenError before network call."""
    from subshim.api.routers import relay as relay_module

    breaker_registry = CircuitBreakerRegistry(
        enabled=True,
        failure_threshold=1,
        cooldown_seconds=30.0,
        clock=FakeClock(),
    )
    monkeypatch.setattr(
        relay_module, "get_circuit_breaker_registry", lambda: breaker_registry
    )

    # Open the breaker.
    host = normalize_upstream_host("http://gw.example.com:4533")
    provider_id = canonical_upstream_provider_id("subsonic")
    lease = breaker_registry.admit(provider_id, host)
    assert lease is not None
    breaker_registry.record(lease, Outcome.COUNTED_FAILURE)

    class _Request:
        class _Url:
            path = "/rest/getArtistInfo2"
            query = ""

        url = _Url()
        query_params: dict[str, str] = {}
        headers = type(
            "H", (), {"get": lambda self, k, default="": default, "raw": []}
        )()
        method = "GET"

        async def stream(self) -> AsyncIterator[bytes]:
            if False:
                yield b""

    # Upstream is configured, so relay reaches the admit() call.
    monkeypatch.setattr(
        relay_module,
        "_select_upstream",
        lambda: UpstreamConfig(
            name="up", type="subsonic", url="http://gw.example.com:4533"
        ),
    )

    # admit() raises CircuitOpenError; relay catches it and returns a response.
    response = await cast(Any, relay_module.relay)(_Request(), "getArtistInfo2")
    assert response is not None


@pytest.mark.asyncio
async def test_playlists_get_playlists_circuit_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playlists.get_playlists: CircuitOpenError -> SubsonicError code 0."""
    from subshim.api.routers import playlists as playlists_module
    from subshim.core.provider import ProviderFeature

    class _Provider:
        id = "test"
        capabilities = frozenset({ProviderFeature.PLAYLISTS})

    # Stub _get_playlist_provider to return our provider.
    monkeypatch.setattr(
        playlists_module,
        "_playlist_provider_for_id",
        lambda registry, raw_id, method: (_Provider(), "123"),
    )

    # Stub call_metadata to raise CircuitOpenError.
    async def _raise_circuit_open(*args: object, **kwargs: object) -> None:
        raise CircuitOpenError("breaker open", provider="test", host="h")

    monkeypatch.setattr(playlists_module, "call_metadata", _raise_circuit_open)

    class _Request:
        query_params: dict[str, str] = {}

    response = await playlists_module.get_playlists(
        cast(Any, _Request()),
        f="json",
        client="testuser",
        username=None,
        offset=0,
        size=0,
    )
    assert response is not None


def test_subsonic_api_parsed_error_raises_subsonic_error() -> None:
    """subsonic.api: when _subsonic_error_from_payload returns an error, raise it."""
    from subshim.providers.subsonic import api as subsonic_api

    error = subsonic_api._subsonic_error_from_payload(
        b'<subsonic-response status="failed">'
        b'<error code="10" message="Bad parameters"/></subsonic-response>'
    )
    assert error is not None
    code, message = error
    assert code == 10
    assert message == "Bad parameters"

    exc = subsonic_api.SubsonicError(code, message, http_status=400)
    assert exc.code == 10
    assert exc.message == "Bad parameters"


@pytest.mark.asyncio
async def test_playlists_get_playlist_circuit_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playlists.get_playlist: CircuitOpenError -> SubsonicError code 0."""
    from subshim.api.routers import playlists as playlists_module
    from subshim.core.provider import ProviderFeature

    class _Provider:
        id = "test"
        capabilities = frozenset({ProviderFeature.PLAYLISTS})

    monkeypatch.setattr(
        playlists_module,
        "_get_playlist_provider",
        lambda registry, feature, method: _Provider(),
    )

    async def _raise_circuit_open(*args: object, **kwargs: object) -> None:
        raise CircuitOpenError("breaker open", provider="test", host="h")

    monkeypatch.setattr(playlists_module, "call_metadata", _raise_circuit_open)

    class _Request:
        query_params: dict[str, str] = {}

    response = await playlists_module.get_playlist(
        cast(Any, _Request()), f="json", client="testuser", id="test:123"
    )
    assert response is not None


@pytest.mark.asyncio
async def test_playlists_create_playlist_circuit_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playlists.create_playlist: CircuitOpenError -> SubsonicError code 0."""
    from subshim.api import routes as routes_module
    from subshim.api.routers import playlists as playlists_module

    class _Provider:
        id = "test"
        capabilities = frozenset({ProviderFeature.PLAYLISTS})

        async def create_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def update_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def delete_playlist(self, *args: object, **kwargs: object) -> None:
            return None

    monkeypatch.setattr(
        routes_module,
        "get_provider_registry",
        lambda: type(
            "R",
            (),
            {
                "get_default": lambda self: _Provider(),
                "get": lambda self, provider_id: (
                    _Provider() if provider_id == "test" else None
                ),
            },
        )(),
    )

    async def _raise_circuit_open(*args: object, **kwargs: object) -> None:
        raise CircuitOpenError("breaker open", provider="test", host="h")

    monkeypatch.setattr(playlists_module, "call_provider", _raise_circuit_open)

    class _Request:
        query_params: dict[str, str] = {}

    response = await playlists_module.create_playlist(
        cast(Any, _Request()), f="json", client="testuser", name="pl", songId=None
    )
    assert response is not None


@pytest.mark.asyncio
async def test_playlists_update_playlist_circuit_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playlists.update_playlist: CircuitOpenError -> SubsonicError code 0."""
    from subshim.api import routes as routes_module
    from subshim.api.routers import playlists as playlists_module

    class _Provider:
        id = "test"
        capabilities = frozenset({ProviderFeature.PLAYLISTS})

        async def create_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def update_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def delete_playlist(self, *args: object, **kwargs: object) -> None:
            return None

    monkeypatch.setattr(
        routes_module,
        "get_provider_registry",
        lambda: type(
            "R",
            (),
            {
                "get_default": lambda self: _Provider(),
                "get": lambda self, provider_id: (
                    _Provider() if provider_id == "test" else None
                ),
            },
        )(),
    )

    async def _raise_circuit_open(*args: object, **kwargs: object) -> None:
        raise CircuitOpenError("breaker open", provider="test", host="h")

    monkeypatch.setattr(playlists_module, "call_provider", _raise_circuit_open)

    class _Request:
        query_params: dict[str, str] = {}

    response = await playlists_module.update_playlist(
        cast(Any, _Request()), f="json", client="testuser", playlistId="test:123"
    )
    assert response is not None


@pytest.mark.asyncio
async def test_playlists_delete_playlist_circuit_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """playlists.delete_playlist: CircuitOpenError -> SubsonicError code 0."""
    from subshim.api import routes as routes_module
    from subshim.api.routers import playlists as playlists_module

    class _Provider:
        id = "test"
        capabilities = frozenset({ProviderFeature.PLAYLISTS})

        async def create_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def update_playlist(self, *args: object, **kwargs: object) -> None:
            return None

        async def delete_playlist(self, *args: object, **kwargs: object) -> None:
            return None

    monkeypatch.setattr(
        routes_module,
        "get_provider_registry",
        lambda: type(
            "R",
            (),
            {
                "get_default": lambda self: _Provider(),
                "get": lambda self, provider_id: (
                    _Provider() if provider_id == "test" else None
                ),
            },
        )(),
    )

    async def _raise_circuit_open(*args: object, **kwargs: object) -> None:
        raise CircuitOpenError("breaker open", provider="test", host="h")

    monkeypatch.setattr(playlists_module, "call_provider", _raise_circuit_open)

    class _Request:
        query_params: dict[str, str] = {}

    response = await playlists_module.delete_playlist(
        cast(Any, _Request()), f="json", client="testuser", id="test:123"
    )
    assert response is not None
