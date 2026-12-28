"""Startup check for provider-specific env vars without an upstream entry."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from subshim.core.config import Settings

#: Registration paths named in the startup warning hint.
PROVIDER_ENV_HINT = (
    "register the provider in config.yaml upstreams, or SUBSHIM_UPSTREAMS JSON, "
    "or the flat SUBSHIM_UPSTREAM_* environment variables"
)

_CORE_SECTIONS = frozenset(name.upper() for name in Settings.model_fields)
_CORE_ENV_VARS = frozenset(
    {f"SUBSHIM_{name}" for name in _CORE_SECTIONS}
    | {
        "SUBSHIM_COMMIT",
        "SUBSHIM_CONFIG_FILE",
        "SUBSHIM_PLUGINS_DIR",
        "SUBSHIM_UPSTREAM_PASS_FILE",
        "SUBSHIM_CLIENT_PASS_FILE",
    }
)


def _is_core_env_var(name: str) -> bool:
    if name in _CORE_ENV_VARS:
        return True
    return (
        name.startswith("SUBSHIM_")
        and "__" in name
        and name[len("SUBSHIM_") :].split("__", 1)[0] in _CORE_SECTIONS
    )


def unregistered_provider_env_vars(
    *,
    known_types: Iterable[str],
    registered_types: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Map known provider types to ``SUBSHIM_<TYPE>_*`` env var names.

    Only env var keys are returned; values are never read. Registered types
    and core settings env vars are ignored.
    """
    environ = os.environ if env is None else env
    registered = {provider_type for provider_type in registered_types if provider_type}
    gaps: dict[str, list[str]] = {}
    for provider_type in sorted(set(known_types) - registered):
        if not provider_type:
            continue
        prefix = f"SUBSHIM_{provider_type.upper().replace('-', '_')}_"
        keys = sorted(
            name
            for name in environ
            if name.startswith(prefix) and not _is_core_env_var(name)
        )
        if keys:
            gaps[provider_type] = keys
    return gaps
