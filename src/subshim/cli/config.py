"""Configuration CLI: validate and dump the effective configuration (1.5.0 B10).

Both commands use the same effective-config resolution as ``subshim serve``:
``load_config`` reads the YAML file and layers ``SUBSHIM_*`` environment
variables (and ``.env``) on top.  Validation is offline and read-only; no
provider, network or storage module is imported to report configuration
errors.  ``dump`` reuses the B8 masking helper from ``core.config_secrets``
so secret values never reach stdout.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, cast

import typer
import yaml
from pydantic import ValidationError

from subshim.core.config import Settings, load_config
from subshim.core.config_secrets import mask_config

config_app = typer.Typer(
    name="config",
    help="Validate and inspect the effective configuration",
    add_completion=False,
)

# Canonical top-level configuration sections shown by ``config dump``.
# Flat environment aliases (``upstream_pass``, ``client_user``, ...) are
# resolved into these sections during validation and are not effective
# configuration keys of their own.
_CONFIG_SECTIONS: tuple[str, ...] = (
    "server",
    "upstreams",
    "clients",
    "auth",
    "storage",
    "logging",
    "observability",
    "path_templates",
    "tagging",
    "lyrics",
    "negative_cache",
    "download",
    "circuit_breaker",
    "enrichment",
    "library",
    "playlist_sync",
)


def _format_location(location: tuple[object, ...]) -> str:
    """Format a pydantic error location as a readable key path."""
    if not location:
        return "config"
    return ".".join(str(part) for part in location)


def _echo_error(message: str) -> None:
    typer.echo(message, err=True)


def _load_effective_config(config_path: Path) -> Settings:
    """Load the effective config or report all errors with key paths."""
    try:
        return load_config(config_path)
    except ValidationError as exc:
        _echo_error(f"Configuration validation failed for {config_path}:")
        for error in exc.errors():
            location = _format_location(tuple(error.get("loc", ())))
            message = str(error.get("msg", "Invalid value"))
            _echo_error(f"  {location}: {message}")
        raise typer.Exit(code=1) from None
    except yaml.YAMLError as exc:
        _echo_error(f"Configuration error: invalid YAML in {config_path}: {exc}")
        raise typer.Exit(code=1) from None
    except (OSError, UnicodeError) as exc:
        _echo_error(f"Configuration error: cannot read {config_path}: {exc}")
        raise typer.Exit(code=1) from None


def _canonical_dump(settings: Settings) -> dict[str, Any]:
    """Return the masked, canonical effective config sections."""
    dumped = settings.model_dump(mode="json")
    canonical = {
        section: dumped[section] for section in _CONFIG_SECTIONS if section in dumped
    }
    return cast(dict[str, Any], mask_config(canonical))


@config_app.command("validate")
def config_validate(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
) -> None:
    """Validate the effective configuration (YAML plus environment overlay).

    Exits 0 when valid and non-zero otherwise; every validation error is
    printed with its configuration key path.  No file is written and no
    provider or network is contacted.
    """
    _load_effective_config(config)
    typer.echo(f"Configuration is valid: {config}")


@config_app.command("dump")
def config_dump(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
) -> None:
    """Print the effective configuration as YAML, with secrets masked.

    The output merges built-in defaults, the YAML file and the ``SUBSHIM_*``
    environment overlay; all secret values are replaced by ``***``.  There is
    deliberately no flag to show secret values.
    """
    settings = _load_effective_config(config)
    typer.echo(
        yaml.safe_dump(
            _canonical_dump(settings),
            sort_keys=False,
            allow_unicode=True,
        )
    )
