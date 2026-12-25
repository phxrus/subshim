"""``*_FILE`` Docker/config secrets and masking helper (1.5.0 B8).

This module is the single place that knows about secret environment variables
and secret config locations:

- the explicit list of ``_FILE`` env vars and their plain counterparts
  (``SUBSHIM_UPSTREAM_PASS_FILE`` -> ``SUBSHIM_UPSTREAM_PASS`` etc.);
  no generic wildcard is supported, only the three listed names;
- loading secrets from files at config load: a missing, unreadable or empty
  file raises :class:`FileSecretError`, which names the variable and the path
  but never the secret content;
- masking secret values in config dumps, log records and error messages via
  :func:`mask_env`, :func:`mask_value` / :func:`mask_config` (mask marker
  ``***``).

B10 `config dump` reuses these helpers; the field list is defined here only
once so it is never duplicated. No new runtime dependencies.

Path strings (the ``_FILE`` values) are treated as opaque values: they are
never parsed with a host path flavour, so POSIX-style (``/run/secrets/...``)
and Windows-style (``C:\\secrets\\...``) path strings are both accepted as
values and masked identically. The actual file is opened with the host's path
flavour.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

#: Mask marker replacing every secret value in logs, dumps and errors.
MASK = "***"

#: ``_FILE`` env var -> plain env var it resolves to. Explicit list only:
#: no env var outside this list is treated as a file secret.
FILE_SECRET_VARS: dict[str, str] = {
    "SUBSHIM_UPSTREAM_PASS_FILE": "SUBSHIM_UPSTREAM_PASS",
    "SUBSHIM_CLIENT_PASS_FILE": "SUBSHIM_CLIENT_PASS",
    "SUBSHIM_YANDEX_OAUTH_TOKEN_FILE": "SUBSHIM_YANDEX_OAUTH_TOKEN",
}

#: Plain env vars whose values are secrets (for masking env dumps).
PLAIN_SECRET_ENV_VARS: frozenset[str] = frozenset(FILE_SECRET_VARS.values())

#: Every secret env var name, plain and ``_FILE`` forms.
SECRET_ENV_VARS: frozenset[str] = frozenset(
    list(FILE_SECRET_VARS) + list(PLAIN_SECRET_ENV_VARS)
)

#: Secret locations in the config structure: key paths into a config dump.
#: ``upstreams`` and ``clients`` are lists, so each path walks every entry.
SECRET_CONFIG_PATHS: tuple[tuple[str, ...], ...] = (
    ("upstreams", "password"),
    ("clients", "password"),
    ("upstreams", "extra", "token"),
)

#: Dict keys treated as secret anywhere in a config/log mapping (defense in
#: depth for type-specific ``extra`` dicts such as ``upstreams[].extra.token``).
#: Together with :data:`SECRET_CONFIG_PATHS` this covers every frozen secret
#: path regardless of nesting depth.
SECRET_DICT_KEYS: frozenset[str] = frozenset({"password", "token"})


class FileSecretError(ValueError):
    """A ``*_FILE`` secret could not be loaded.

    The message names the ``_FILE`` variable and the file path but never the
    secret content, so it is safe to surface in startup errors and logs.
    """


def load_file_secret(var: str, path: str) -> str:
    """Read one secret from the file named by a ``_FILE`` env var.

    The file is read as UTF-8 text and exactly one trailing ``\\n`` is
    stripped (other characters, including further newlines, are preserved).
    Raises :class:`FileSecretError` naming ``var`` and ``path`` when the file
    is missing, unreadable, or empty after stripping.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
    except FileNotFoundError as exc:
        raise FileSecretError(f"secret file for {var} not found: {path}") from exc
    except OSError as exc:
        raise FileSecretError(f"cannot read secret file for {var}: {path}") from exc
    if content.endswith("\n"):
        content = content[:-1]
    if content == "":
        raise FileSecretError(f"secret file for {var} is empty: {path}")
    return content


def load_file_secrets(env: Mapping[str, str]) -> dict[str, str]:
    """Read every set ``_FILE`` var.

    Returns ``{plain_env_var: secret}``. Raises :class:`FileSecretError`
    (naming the var and path, never the content) for the first bad file.
    """
    secrets: dict[str, str] = {}
    for file_var, plain_var in FILE_SECRET_VARS.items():
        path = env.get(file_var)
        if not path:
            continue
        secrets[plain_var] = load_file_secret(file_var, path)
    return secrets


def apply_file_secrets(env: Mapping[str, str] = os.environ) -> dict[str, str]:
    """Resolve ``_FILE`` secrets into ``os.environ`` as the plain env vars.

    Returns ``{plain_env_var: secret}``. A file-resolved value wins over an
    already-set plain env var; when both are set a warning is logged naming
    the variables (never the values). Missing/unreadable/empty files raise
    :class:`FileSecretError`, so config load fails fast before serving.

    Called by :func:`subshim.core.config.load_config` before
    :class:`subshim.core.config.Settings` is built, so file secrets flow into
    the matching settings fields exactly like plain env vars. The resolved
    plain env vars are also kept in ``os.environ`` for consumers that read the
    environment directly (for example the yandex provider package reading
    ``SUBSHIM_YANDEX_OAUTH_TOKEN``).
    """
    secrets = load_file_secrets(env)
    for file_var, plain_var in FILE_SECRET_VARS.items():
        if env.get(file_var) and env.get(plain_var):
            logging.warning(
                "%s and %s are both set; %s wins, the plain value is ignored",
                file_var,
                plain_var,
                file_var,
            )
    os.environ.update(secrets)
    return secrets


def is_secret_env_var(name: str) -> bool:
    """Return whether ``name`` is exactly one of the secret env var names."""
    return name in SECRET_ENV_VARS


def mask_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of ``env`` with every secret env var replaced by :data:`MASK`.

    Values (paths included) are masked by var name, so POSIX-style and
    Windows-style path strings are masked alike without being parsed.
    """
    return {
        key: (MASK if key in SECRET_ENV_VARS else value) for key, value in env.items()
    }


def mask_value(value: Any, *, secrets: frozenset[str] = frozenset()) -> Any:
    """Recursively mask secrets in nested dicts/lists.

    Dict keys in :data:`SECRET_DICT_KEYS`` (``password``, ``token``) are
    replaced by :data:`MASK`; string values present in ``secrets`` are
    replaced too; lists and mappings recurse. Values already equal to
    :data:`MASK` are left alone, so masking an already-masked structure is
    a no-op (no double masking).
    """
    if isinstance(value, Mapping):
        return {
            key: MASK
            if str(key) in SECRET_DICT_KEYS
            else mask_value(nested, secrets=secrets)
            for key, nested in value.items()
        }
    if isinstance(value, list):
        return [mask_value(item, secrets=secrets) for item in value]
    if isinstance(value, str) and value != MASK and value in secrets:
        return MASK
    return value


def mask_config(config: Any, *, secrets: frozenset[str] = frozenset()) -> Any:
    """Mask secret values in a config dump (nested dicts/lists of primitives).

    The secret dict keys (``password``, ``token``) cover the frozen paths
    ``upstreams[].password``, ``clients[].password`` and
    ``upstreams[].extra.token`` wherever they appear; ``secrets`` additionally
    masks any string equal to a configured secret value. See
    :func:`mask_value`.
    """
    return mask_value(config, secrets=secrets)
