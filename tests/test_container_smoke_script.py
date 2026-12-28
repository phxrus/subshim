"""Check the CI smoke bash script against a live server (item 32).

In CI the script ``tests/smoke/container_smoke.sh`` runs against a container
(which has curl and ``localhost:18080``). This test starts the same ``get_app()``
in a real uvicorn with the local provider over a generated fixture and runs the
same script locally, so that the path inside pytest does not regress. If bash
is unavailable, the test is skipped.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from smoke.make_fixture import write_fixture


def _smoke_bash() -> str | None:
    """Bash that can run the script: on Windows only Git Bash
    (WSL cannot do host ports)."""
    if os.name == "nt":
        candidate = Path("C:/Program Files/Git/bin/bash.exe")
        return str(candidate) if candidate.exists() else None
    return shutil.which("bash")


SMOKE_BASH = _smoke_bash()


@pytest.fixture
def live_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, str, str]]:
    """Start uvicorn with the local provider over a generated media fixture."""
    write_fixture(tmp_path / "music")

    import subshim.core.config as config_module

    saved = config_module.settings
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "smoke")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "smokepass")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_TYPE", "local")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", str(tmp_path / "music"))
    # Explicit sqlite path: SUBSHIM_DATA_DIR only rewrites YAML defaults, not
    # the "./data/library.db" fallback, so set the path directly.
    monkeypatch.setenv("SUBSHIM_STORAGE__SQLITE_PATH", str(data / "library.db"))
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(data))
    config_module.settings = None
    monkeypatch.setattr(config_module, "_load_yaml_config", lambda *_a, **_k: {})

    config_module.load_config()
    # SUBSHIM_DATA_DIR rewrites the default "/data/..." paths by string
    # replacement ("/data/x" -> "<data_dir>/x"); with no /data prefix on
    # Windows it becomes "<data_dir>/data/library.db". Point sqlite at the
    # actual file so startup does not open "./data/library.db".
    loaded = config_module.settings
    assert loaded is not None
    loaded.storage.sqlite_path = str(data / "library.db")
    # The session conftest fixture loads a different config, so the global
    # settings can be swapped out from under the app's lazily-read state.
    # Rebuild the app after the config above is in place.
    import subshim.api.main as main_module

    # Reset cached services alongside the app so the live server uses the
    # local provider registry created for this fixture, not one left over from
    # an earlier test in the same process.
    for name in (
        "_app",
        "_provider_registry",
        "_storage",
        "_library_service",
        "_stream_service",
        "_enrichment_service",
    ):
        monkeypatch.setattr(main_module, name, None)
    app = main_module.get_app()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    try:
        thread.start()
    except RuntimeError as exc:  # pragma: no cover - sandbox without threads
        pytest.skip(f"threads unavailable: {exc}")

    deadline = time.time() + 30
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}", "smoke", "smokepass"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        config_module.settings = saved


def test_container_smoke_script(live_server: tuple[str, str, str]) -> None:
    """The smoke script passes ping -> getIndexes -> search3 -> stream."""
    if SMOKE_BASH is None:
        pytest.skip("compatible bash (Git Bash on Windows) not found")
    base_url, user, password = live_server
    script = Path(__file__).parent / "smoke" / "container_smoke.sh"
    env = {
        "BASE_URL": base_url,
        "U": user,
        "P": password,
        "CONTAINER": "none",
        "PATH": os.environ.get("PATH", ""),
    }
    result = subprocess.run(
        [SMOKE_BASH, str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SMOKE OK" in result.stdout


def test_subsonic_query_param_auth_against_live_server(
    live_server: tuple[str, str, str],
) -> None:
    """ping + getMusicFolders authenticate via u/p from the query string,
    with no override."""
    import httpx

    base_url, user, password = live_server
    params = {"u": user, "p": password, "v": "1.16.1", "c": "ci", "f": "json"}
    ping = httpx.get(f"{base_url}/rest/ping.view", params=params)
    assert ping.status_code == 200
    folders = httpx.get(f"{base_url}/rest/getMusicFolders.view", params=params)
    assert folders.status_code == 200
    assert (
        folders.json()["subsonic-response"]["musicFolders"]["musicFolder"][0]["id"]
        == "local"
    )
