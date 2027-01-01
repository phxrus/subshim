"""Provider selection for canonical and bare upstream IDs (item 333).

Provider-qualified IDs (``<provider>:<external>`` or
``<provider>:<kind>:<external>``) always route to the named provider and never
fall back to another provider. Bare upstream IDs (an external ID with no
registered provider prefix, optionally carrying a canonical kind such as
``song:`` or ``album:``) are resolved by probing the default provider first
and then the remaining providers in registration/configuration order. The
first provider that resolves the ID wins, so collisions are deterministic.
"""

from __future__ import annotations

from subshim.core.provider import MusicProvider, ProviderRegistry

ENTITY_KINDS = frozenset({"artist", "album", "playlist", "song", "track"})
TRACK_KINDS = ("song:", "track:")
TRACK_KIND_NAMES = frozenset({"song", "track"})


class UnknownProviderError(ValueError):
    """An explicit provider prefix does not name a registered provider."""

    def __init__(self, provider_id: str) -> None:
        self.provider_id = provider_id
        super().__init__(f"Provider not found: {provider_id}")


def strip_track_kind_segment(external_id: str) -> str:
    """Strip one leading canonical ``song:``/``track:`` kind segment."""
    for prefix in TRACK_KINDS:
        if external_id.startswith(prefix):
            return external_id[len(prefix) :]
    return external_id


def _resolve_kind_first_provider(
    kind: str,
    remainder: str,
    registry: ProviderRegistry,
    *,
    strip_track_kind: bool,
) -> tuple[MusicProvider | None, str]:
    """Resolve ``<kind>:<provider>:<external>`` when the provider is known."""
    if ":" not in remainder:
        return None, ""
    provider_prefix, provider_remainder = remainder.split(":", 1)
    provider = registry.get(provider_prefix)
    if provider is None:
        if provider_prefix not in ENTITY_KINDS:
            raise UnknownProviderError(provider_prefix)
        return None, ""
    if strip_track_kind:
        return provider, strip_track_kind_segment(provider_remainder)
    return provider, f"{kind}:{provider_remainder}"


def resolve_provider_id(
    item_id: str,
    registry: ProviderRegistry,
    *,
    strip_track_kind: bool = True,
) -> tuple[MusicProvider, str, bool]:
    """Resolve *item_id* to ``(provider, external_id, is_bare)``.

    ``is_bare`` is true when the ID has no registered provider prefix (either
    no colon, or a canonical kind prefix such as ``song:``). Callers can then
    probe the remaining providers in deterministic order. A colon prefix that
    is neither a registered provider nor a canonical kind is treated as an
    explicit unknown provider and raises :class:`UnknownProviderError`; there
    is no fallback in that case. Both ``<provider>:<kind>:<external>`` and
    ``<kind>:<provider>:<external>`` route to the named provider with the raw
    external id.
    """
    if ":" in item_id:
        prefix, remainder = item_id.split(":", 1)
        provider = registry.get(prefix)
        if provider is not None:
            external_id = (
                strip_track_kind_segment(remainder) if strip_track_kind else remainder
            )
            return provider, external_id, False
        if prefix not in ENTITY_KINDS:
            raise UnknownProviderError(prefix)
        if prefix in TRACK_KIND_NAMES:
            provider, external_id = _resolve_kind_first_provider(
                prefix,
                remainder,
                registry,
                strip_track_kind=strip_track_kind,
            )
            if provider is not None:
                return provider, external_id, False

    default = registry.get_default()
    if default is None:
        raise ValueError("No providers available")
    external_id = strip_track_kind_segment(item_id) if strip_track_kind else item_id
    return default, external_id, True


def fallback_providers(
    registry: ProviderRegistry, first: MusicProvider
) -> list[MusicProvider]:
    """Remaining providers to probe for a bare ID in registration order."""
    return [provider for provider in registry.all() if provider is not first]
