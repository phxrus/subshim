"""Subshim — a thin Subsonic to external music sources shim."""

__all__ = ["__version__"]

from importlib.metadata import version

__version__: str = version("subshim")
