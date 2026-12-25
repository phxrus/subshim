"""Generate a deterministic offline plugin fixture for container smoke (1.5.0 B7a).

Writes:

* ``<out>/wheels/subshim_provider_yandex-0.0.1-py3-none-any.whl`` - a minimal
  provider wheel whose entry point is ``yandex`` and whose metadata declares
  the ``subshim-plugin-api-1`` extra.
* ``<out>/config/plugins.yaml`` - an exact-pinned manifest for that wheel.
* ``<out>/config/config.yaml`` - a server config selecting ``type: yandex``.

The wheel is built with the standard library only so CI can sync plugins
offline (``PIP_NO_INDEX=1 PIP_FIND_LINKS=/wheels``) without depending on PyPI
or on the version of an external provider matching the local core version.
"""

from __future__ import annotations

import base64
import hashlib
import io
import pathlib
import zipfile

PLUGIN_NAME = "subshim-provider-yandex"
PLUGIN_VERSION = "0.0.1"
PLUGIN_MODULE = "subshim_provider_yandex"
WHEEL_FILENAME = "subshim_provider_yandex-0.0.1-py3-none-any.whl"
ENTRY_POINT_NAME = "yandex"
ENTRY_POINT_VALUE = "subshim_provider_yandex:YandexProvider"

_ZIP_TIMESTAMP = (2020, 1, 1, 0, 0, 0)

_PROVIDER_SOURCE = '''"""Offline smoke-test provider for the Subshim container."""

from __future__ import annotations

from typing import Any, ClassVar

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider


class YandexProvider(MusicProvider):
    """Minimal yandex provider: loads and resolves, has no media."""

    id: ClassVar[str] = "yandex"
    name: ClassVar[str] = "Yandex (smoke fixture)"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError("smoke fixture provider has no stream")
'''

_METADATA = f"""Metadata-Version: 2.1
Name: {PLUGIN_NAME}
Version: {PLUGIN_VERSION}
Summary: Deterministic offline yandex provider fixture for container smoke tests
Requires-Python: >=3.12
Requires-Dist: httpx>=0.27.0
Requires-Dist: subshim>=0.0.0
Provides-Extra: subshim-plugin-api-1
"""

_WHEEL = """Wheel-Version: 1.0
Generator: subshim-smoke
Root-Is-Purelib: true
Tag: py3-none-any
"""

_ENTRY_POINTS = f"""[subshim.providers]
{ENTRY_POINT_NAME} = {ENTRY_POINT_VALUE}
"""

_PLUGINS_MANIFEST = f"plugins:\n  - {PLUGIN_NAME}=={PLUGIN_VERSION}\n"

_CONFIG = """server:
  host: "0.0.0.0"
  port: 8080

upstreams:
  - name: "yandex"
    type: "yandex"
    default: true
    priority: 10

clients:
  - username: "admin"
    password: "smokepass"

storage:
  backend: "sqlite"
  sqlite_path: "/data/library.db"
  wal_mode: true

download:
  enabled: false
  downloads_dir: "/data/downloads"
  persisted_dir: "/data/downloads-persisted"
"""


def _record_line(name: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return f"{name},sha256={digest.decode('ascii')},{len(data)}"


def wheel_bytes() -> bytes:
    """Return the deterministic plugin wheel bytes."""
    dist_info = f"{PLUGIN_MODULE}-{PLUGIN_VERSION}.dist-info"
    files: dict[str, bytes] = {
        f"{PLUGIN_MODULE}/__init__.py": _PROVIDER_SOURCE.encode("utf-8"),
        f"{dist_info}/METADATA": _METADATA.encode("utf-8"),
        f"{dist_info}/WHEEL": _WHEEL.encode("utf-8"),
        f"{dist_info}/entry_points.txt": _ENTRY_POINTS.encode("utf-8"),
        f"{dist_info}/top_level.txt": f"{PLUGIN_MODULE}\n".encode(),
    }
    record_name = f"{dist_info}/RECORD"
    record = "\n".join(
        [_record_line(name, data) for name, data in sorted(files.items())]
        + [f"{record_name},,"]
    )
    files[record_name] = (record + "\n").encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def write_fixture(out: pathlib.Path) -> pathlib.Path:
    """Write the wheelhouse and plugin configs into ``out``."""
    wheels = out / "wheels"
    config = out / "config"
    wheels.mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    wheel_path = wheels / WHEEL_FILENAME
    wheel_path.write_bytes(wheel_bytes())
    (config / "plugins.yaml").write_text(_PLUGINS_MANIFEST, encoding="utf-8")
    (config / "config.yaml").write_text(_CONFIG, encoding="utf-8")
    return wheel_path


def main(argv: list[str] | None = None) -> int:
    import sys

    args = sys.argv[1:] if argv is None else argv
    out = pathlib.Path(args[0] if args else "build/plugin-smoke")
    print(write_fixture(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
