"""Fetch an upgrade candidate's new bytes and hand them to ``replace_track``.

The fetch step gates on the provider's ``STREAM`` capability, makes exactly one
``open_stream`` call into a sibling ``.part-<suffix>`` file while hashing the
bytes, checks the provider-reported size when present, and returns the result
of the existing replace unit. Retrying stays the caller's decision.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

import aiofiles
import aiofiles.os
import structlog

from subshim.core.circuit_breaker import call_provider
from subshim.core.config import get_settings
from subshim.core.models import StreamHandle
from subshim.core.provider import MusicProvider, ProviderFeature
from subshim.services.replace import replace_track
from subshim.storage.sqlite_index import LibraryIndexStore

logger = structlog.get_logger()


@dataclass(frozen=True)
class UpgradeCandidate:
    """A library track being upgraded from a provider-side track."""

    library_root: str  # 'downloads' or 'persisted'
    library_local_path: str
    provider: MusicProvider
    provider_track_id: str


class UpgradeApplyError(RuntimeError):
    """A fetch-stage failure that names the candidate it happened to."""

    def __init__(self, message: str, *, candidate: UpgradeCandidate) -> None:
        self.provider_id = candidate.provider.id
        self.provider_type = type(candidate.provider).__name__
        self.track_id = candidate.provider_track_id
        super().__init__(f"{message} ({_identity(candidate)})")


class StreamCapabilityError(UpgradeApplyError):
    """The supplying provider does not declare ``ProviderFeature.STREAM``."""


class StreamFetchError(UpgradeApplyError):
    """``open_stream`` failed or the stream broke while downloading."""


class StreamSizeMismatchError(UpgradeApplyError):
    """Downloaded byte count differs from the provider-reported size."""


def _identity(candidate: UpgradeCandidate) -> str:
    return (
        f"provider={candidate.provider.id}/{type(candidate.provider).__name__}, "
        f"track={candidate.provider_track_id}"
    )


def _library_dir(candidate: UpgradeCandidate) -> Path:
    settings = get_settings()
    if candidate.library_root == "downloads":
        return Path(settings.download.downloads_dir)
    if candidate.library_root == "persisted":
        return Path(settings.download.persisted_dir)
    msg = (
        f"Invalid library root: {candidate.library_root!r}. "
        f"Expected 'downloads' or 'persisted' ({_identity(candidate)})"
    )
    raise ValueError(msg)


async def _discard(part_path: Path, candidate: UpgradeCandidate) -> None:
    try:
        await aiofiles.os.remove(part_path)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning(
            "upgrade_apply_cleanup_failed",
            provider=candidate.provider.id,
            track_id=candidate.provider_track_id,
            path=str(part_path),
            error=str(exc),
        )


async def _close(handle: StreamHandle, candidate: UpgradeCandidate) -> None:
    try:
        await handle.close()
    except Exception as exc:  # noqa: BLE001 - close failure must not hide the fetch error
        logger.warning(
            "upgrade_apply_stream_close_failed",
            provider=candidate.provider.id,
            track_id=candidate.provider_track_id,
            error=str(exc),
        )


async def apply_candidate(
    candidate: UpgradeCandidate, *, index_store: LibraryIndexStore
) -> None:
    """Fetch the candidate's bytes and replace the library file with them.

    Raises:
        StreamCapabilityError: The provider does not declare STREAM.
        StreamFetchError: Opening or reading the stream failed.
        StreamSizeMismatchError: The stream length differs from content_length.
        ReplaceError: Raised by ``replace_track`` (including rollback state).
    """
    provider = candidate.provider
    capabilities = getattr(provider, "capabilities", None) or frozenset()
    if ProviderFeature.STREAM not in capabilities:
        raise StreamCapabilityError(
            f"provider does not declare capability {ProviderFeature.STREAM.value!r} "
            "(STREAM)",
            candidate=candidate,
        )

    destination = _library_dir(candidate) / candidate.library_local_path
    part_path = destination.with_name(f"{destination.name}.part-{uuid.uuid4().hex[:8]}")

    try:
        handle = await call_provider(
            None, provider, "open_stream", candidate.provider_track_id
        )
    except Exception as exc:  # noqa: BLE001 - transport failure with candidate identity
        raise StreamFetchError(
            f"open_stream failed: {exc}", candidate=candidate
        ) from exc

    digest = hashlib.sha256()
    size = 0
    try:
        try:
            await aiofiles.os.makedirs(destination.parent, exist_ok=True)
            async with aiofiles.open(part_path, "wb") as fh:
                async for chunk in handle:
                    await fh.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        except Exception as exc:  # noqa: BLE001 - stream failure with candidate identity
            await _discard(part_path, candidate)
            raise StreamFetchError(
                f"stream failed: {exc}", candidate=candidate
            ) from exc
    finally:
        await _close(handle, candidate)

    expected_size = handle.content_length
    if expected_size is not None and size != expected_size:
        await _discard(part_path, candidate)
        raise StreamSizeMismatchError(
            f"size mismatch: provider declared {expected_size} bytes, "
            f"stream yielded {size}",
            candidate=candidate,
        )

    return await replace_track(
        new_temp_path=part_path,
        expected_size=expected_size if expected_size is not None else size,
        expected_hash=digest.hexdigest(),
        library_root=candidate.library_root,
        library_local_path=candidate.library_local_path,
        index_store=index_store,
    )
