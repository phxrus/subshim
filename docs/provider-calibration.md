---
modified: 2026-12-16T09:50:00+05:00
---

# Provider calibration: the conformance suite against the installed `local` provider

This is a run log, not a design note. It records one attempt to run the provider
conformance suite against the built-in `local` provider the way an external
consumer would run it: a wheel installed into a clean virtual environment, with
no development dependencies and no repository on `sys.path`. It records where
the procedure had to deviate, and where the contract and the suite disagree.
No code, testkit or contract change is proposed here; the decision belongs to
Epic 3.5 item 3.5.2. Every deviation these logs record is brought together,
with its classification and the open contract questions, in
[provider-deviations.md](provider-deviations.md).

## Environment

| | |
|---|---|
| Commit | `79255ef` on `phxrus/calibration-local` (same tree as `main` at run time) |
| Version | `0.2.1.dev5` (`git describe` reported `v0.2.1-5-g79255ef`) |
| Host | Windows 11, 10.0.26100 |
| Interpreter | CPython 3.13.15 (`python` on `PATH`) |
| Installer | uv 0.12.3 |
| Run date | 2026-12-15 |

## The run

**1. Build the wheel.**

```console
$ git archive -o "$env:TEMP/conf35/src.zip" HEAD        # exit 0, 157 files
$ Expand-Archive ...                                    # same tree, no `.git`
$ $env:SETUPTOOLS_SCM_PRETEND_VERSION = "0.2.1.dev5"
$ python -m build --wheel --no-isolation --outdir "%TEMP%/conf35/dist"
build wheel exit: 0
wheel: subshim-0.2.1.dev5-py3-none-any.whl 99830 bytes
```

**2. Install it into a clean virtual environment.**

```console
$ python -m venv "%TEMP%/conf35/venv"                   # exit 0
$ uv pip install --python "%TEMP%/conf35/venv/Scripts/python.exe" \
      "%TEMP%/conf35/dist/subshim-0.2.1.dev5-py3-none-any.whl" pytest
install wheel + pytest exit: 0
```

The environment holds `subshim 0.2.1.dev5`, its thirteen runtime dependencies
(`fastapi`, `uvicorn`, `pydantic`, `pydantic-settings`, `httpx`, `mutagen`,
`structlog`, `python-multipart`, `pyyaml`, `typer`, `rich`,
`prometheus-client`, `aiofiles`), `pytest 9.2.0` and `pip 26.2.1`. No `ruff`,
no `mypy`, no `pytest-cov`, no `pytest-asyncio`, no `diff-cover`.

```console
$ .../venv/Scripts/python.exe -c "import subshim; print(subshim.__file__)"
.../conf35/venv/Lib/site-packages/subshim/__init__.py
$ .../venv/Scripts/python.exe -c "from importlib.metadata import entry_points; \
    print([(e.name, e.value) for e in entry_points(group='subshim.providers')])"
[('local', 'subshim.providers.local.provider:LocalProvider'),
 ('subsonic_upstream', 'subshim.providers.subsonic.provider:SubsonicUpstreamProvider')]
```

**3. Run the conformance selector from an empty directory.**

```console
$ cd "%TEMP%/conf35/run"                                # empty, outside the checkout
$ .../venv/Scripts/python.exe -m pytest -m conformance -q -o addopts=""

no tests ran in 0.01s
SELECTOR_EXIT=5

$ .../venv/Scripts/python.exe -m pytest --conformance -q -o addopts=""

no tests ran in 0.01s
CONFORMANCE_OPTION_EXIT=5
```

Both truthful ways into the suite accept the run — `-m conformance` does not
warn about an unknown marker and `--conformance` is not rejected — and both
select zero tests. `pytest` exits 5, which is "no tests collected", not a
pass and not a failure.

**4. Why nothing is collected.** The plugin ships; the tests do not.

```console
$ .../venv/Scripts/python.exe -c "from importlib.metadata import entry_points; \
    print([(e.name, e.value) for e in entry_points(group='pytest11')])"
[('anyio', 'anyio.pytest_plugin'),
 ('subshim-testkit', 'subshim.testkit.conformance_plugin')]
$ .../venv/Scripts/python.exe -c "import zipfile, glob; \
    z = zipfile.ZipFile(glob.glob('%TEMP%/conf35/dist/*.whl')[0]); \
    print([n for n in z.namelist() if 'test' in n.lower()])"
['subshim/testkit/__init__.py',
 'subshim/testkit/conformance_plugin.py',
 'subshim/testkit/plugin.py']
```

The wheel carries the testkit — the `provider_class` fixture, the `check_*`
functions and the `--conformance` option — but no test module. The suite that
calls those checks is `tests/test_conformance.py`, which `pyproject.toml` does
not package: the distribution ships `subshim*` only
([`pyproject.toml:5-7`](../pyproject.toml)). The project's own CI works around
the same fact by pointing `pytest` at the file in the checkout:
`.venv/bin/python -m pytest tests/test_conformance.py --conformance -q -o addopts=''`
([`.github/workflows/ci.yml:231`](../.github/workflows/ci.yml)).

**Control — the same suite from the source tree.** Against the same commit,
with development extras installed:

```console
$ uv run pytest -m conformance -q -o addopts=""
14 passed, 558 deselected, 1 warning in 7.92s       exit 0
$ uv run pytest tests/test_conformance.py --conformance -q -o addopts=""
14 passed, 1 warning in 5.30s                       exit 0
```

Fourteen is seven checks — `capabilities`, `search`, `get_track` idempotence,
`open_stream`, cover art, query-sensitivity of the search sentinel, declared
capabilities — times two providers (`local`, `subsonic_upstream`). The suite is
real, it passes, and it can only run from the checkout.

## Which of the two things this run proves

Two different questions are easy to conflate here, and the difference between
them is the deliverable, not the pass count:

- **A run that installs the wheel but invokes `tests/test_conformance.py` from
  a checkout** — the shape this project's CI uses, and the shape a parallel
  lane used to report 14 passed with no deviations — **proves the wheel loads
  and answers**: the installed provider is resolved through its entry point,
  constructed from a config dict, and passes all seven checks.
- **This run** — the same wheel installed the same way, but `pytest` started in
  an empty directory with no checkout on `sys.path` — **proves a wheel-only
  consumer cannot run the suite**: both selectors collect zero tests and exit 5.

This log reports the second result. It does not contradict the first: same
wheel, same provider, different question. A green conformance number produced by
the first shape is not evidence for the second shape, and no wheel-only consumer
can reproduce it today.

## Scope of this result

The local provider is a baseline, not the contract. It runs in-process against a
filesystem this repository controls, so a clean run here says the contract holds
for the provider that was written next to it - not that the contract is complete
or that an independent implementation can satisfy it. The contract is calibrated
on Yandex in 3.5.3, which is the run that can fail for reasons this repository
cannot control. Until that run exists, "0 deviations" describes the local
provider only, and the deviation list in this document is the input to that
second run, not a verdict on the contract.

## Where this run deviated from the stated procedure

| # | Deviation | Why |
|---|---|---|
| P1 | The wheel was built from a `git archive` export of `HEAD` in a temporary directory, not in place in the checkout | On this host a sandboxed Python process cannot create files under the checkout (`src/subshim.egg-info`, `src/subshim/_version.py`), so `uv build` and `python -m build` fail there with `PermissionError`. The exported tree is the same 157 files at the same commit. |
| P2 | `SETUPTOOLS_SCM_PRETEND_VERSION=0.2.1.dev5` | The export has no `.git`, so `setuptools-scm` would fall back to `0.0.0`. The value is the version `git describe` yields for this commit. |
| P3 | Built and installed with CPython 3.13.15 from `PATH`, not the uv-managed 3.12 that CI uses | The uv-managed interpreter is denied writes in the checkout on this host; CPython 3.13 is allowed. The project requires `>=3.12`, so 3.13 is supported, but this is not the interpreter CI's conformance job uses (`.github/workflows/ci.yml:203` pins `3.12`). |
| P4 | Packages installed with `uv pip install` instead of `python -m pip install` | PyPI is not reachable from this host: `Invoke-WebRequest https://pypi.org/simple/` gave up after 10 s, and `uv pip install subshim==0.2.0` failed with `Failed to fetch https://pypi.org/simple/subshim/: operation timed out`. uv resolved the local wheel and `pytest` from its cache; no extra package was added. |
| P5 | `-o addopts=""` on every `pytest` invocation | The project sets `addopts = "-xvs --tb=short"`; the project's own CI passes the same override in its conformance job. |

None of these touches the provider, the testkit or the wheel's contents: the
installed distribution lists exactly the files the package configuration
declares (see step 4).

## What each procedure deviation turns into

| # | Standing rule | Where it belongs |
|---|---|---|
| P1 | In a sandboxed lane, build from a `git archive` export: a sandboxed Python process cannot write under the checkout, so `uv build` and `python -m build` fail there with `PermissionError` on `src/subshim.egg-info` and `src/subshim/_version.py`. | The runner (3.5.5), not each task spec. |
| P2 | An exported tree has no `.git`, so `setuptools-scm` yields `0.0.0`: set `SETUPTOOLS_SCM_PRETEND_VERSION` to the `git describe` value, then assert it - the version the installed package reports must match the wheel filename, or the run is void. | The runner. |
| P3 | The interpreter was CPython 3.13. `requires-python` is `>=3.12` and the classifiers name 3.12 and 3.13, so the run stayed in policy, but every CI job and the release workflow pin 3.12. A result on 3.13 alone does not cover the supported floor, so the runner runs on 3.12 and prints the version it used. | The runner. |
| P4 | `uv pip install` into the target venv rather than `uv sync`: the point of the run is a venv derived only from the wheel, not from the lockfile. | The runner, as a step rather than a deviation. |
| P5 | `-o addopts=''` on every conformance invocation: the repository's default addopts carry `-xvs`, which stops at the first failure and hides the rest of the suite, so a partly failing run would look short instead of red. A collected-test count of zero is a failure, not an empty pass (D1). | The runner and any hand-run recorded in a log. |

These five are the environment contract that 3.5.3 (Yandex) and the runner in
3.5.5 inherit, and a run that cannot satisfy one records the deviation and its
reason, as this log does.

## Deviations found

| # | Where (file:line) | What the contract says | What the provider (or testkit) actually does |
|---|---|---|---|
| D1 | [`pyproject.toml:5-7`](../pyproject.toml), [`tests/test_conformance.py:37`](../tests/test_conformance.py), [`ci.yml:231`](../.github/workflows/ci.yml), [`docs/release.md:64`](release.md) | [`docs/provider-template.md:390-408`](provider-template.md) tells a provider to run its CI with `--conformance`, and [`docs/provider-template.md:448`](provider-template.md) says each provider package carries `tests/test_conformance.py`. For a built-in provider the package that would carry it is `subshim` itself. | The built-in providers' suite lives in the repository only: the installed wheel holds `subshim/testkit/*` and no test module, so `pytest -m conformance` and `pytest --conformance` collect zero tests (exit 5) against an installed `local` provider. The suite runs only from the source tree, which is exactly how the project's CI runs it. The release gate in [`docs/release.md:64`](release.md) — install the published version into a clean environment and run the conformance selector there — cannot pass for the same reason. |
| D2 | [`src/subshim/providers/local/provider.py:434`](../src/subshim/providers/local/provider.py), [:455](../src/subshim/providers/local/provider.py) | `COVER_ART` returns `bytes \| None` ([`docs/provider-template.md:233`](provider-template.md), [:377](provider-template.md)); the testkit repeats it ([`src/subshim/testkit/plugin.py:266`](../src/subshim/testkit/plugin.py)). | `LocalProvider.get_cover` is annotated `-> bytes` and raises `FileNotFoundError` for an album without a cover. The service layer agrees with the provider ([`src/subshim/services/stream.py:209`](../src/subshim/services/stream.py)), and [`tests/test_local_provider.py:107`](../tests/test_local_provider.py) asserts the raise. The conformance check exercises a cover that exists only ([`tests/test_conformance.py:284-292`](../tests/test_conformance.py)), so the suite cannot tell which of the two contracts a provider honors. |
| D3 | [`src/subshim/core/provider.py:57`](../src/subshim/core/provider.py), [`src/subshim/providers/local/provider.py:307`](../src/subshim/providers/local/provider.py) | `LIBRARY_TRACKS` is probed through `get_all_artists` ([`docs/provider-template.md:213-215`](provider-template.md) states the mapping). | `LocalProvider` declares `LIBRARY_TRACKS` and implements `get_all_artists`, but no track-listing method at all, so the capability check for library tracks validates an artist listing. A provider cannot violate the contract here, and the suite cannot verify track enumeration. |
| D4 | [`README.md:69`](../README.md), [`src/subshim/api/routers/playlists.py:121`](../src/subshim/api/routers/playlists.py) | [`README.md:69`](../README.md) lists "Playlists (read and write), favourites (star/unstar), ratings, scrobble" as a server feature and names no provider. The capability map requires `get_playlists` for `PLAYLISTS` ([`src/subshim/core/provider.py:58`](../src/subshim/core/provider.py)), and the base class answers reads with an empty list and writes with `NotImplementedError` ([`src/subshim/core/provider.py:162-190`](../src/subshim/core/provider.py)). | `LocalProvider` declares none of `PLAYLISTS`, `STARRED`, `RATINGS` and implements no playlist, star or rating method, so a `local`-only deployment serves an empty playlist list and an error response on playlist write. The blanket README line holds only for `subsonic_upstream`; the text is the deviation, not the provider. |

D1 is the finding this run was for: the selector cannot be pointed at an
installed provider, so no calibration of a provider can be reproduced from the
published artifact. D2 and D3 are contract gaps that the run exposed on the way:
the suite passes while the documented return type and the implemented one are
different, and one capability name is verified by a method with a different
meaning. D4 is a documentation gap: the README credits the server with playlist
read/write, favourites and ratings without naming the provider that serves them.

## Checked and refuted: the playlist lead

The lead under test was "`LocalProvider` implements `create_playlist`,
`update_playlist` and `delete_playlist` but declares no `PLAYLISTS` capability".
Both halves are false at `79255ef`:

```console
$ uv run python -c "from subshim.providers.local.provider import LocalProvider as L; \
    print(sorted(n for n in L.__dict__ if not n.startswith('__')))"
['_abc_impl', '_content_type', '_ensure_index', '_parse_track', '_scan_folder',
 'capabilities', 'close', 'get_album', 'get_album_list', 'get_all_artists',
 'get_artist', 'get_cover', 'get_random_songs', 'get_songs_by_genre',
 'get_track', 'id', 'name', 'open_stream', 'search', 'search_all']
$ uv run python -c "from subshim.providers.local.provider import LocalProvider as L; \
    print(sorted(getattr(L, 'capabilities')))"
['cover_art', 'get_album', 'get_artist', 'get_track', 'library_tracks',
 'search', 'stream']
```

`LocalProvider` has no playlist method, and it declares no `PLAYLISTS`
capability, which is consistent: the mapping at
[`src/subshim/core/provider.py:58`](../src/subshim/core/provider.py) requires
`get_playlists` for that capability. Playlist writes exist only in
`SubsonicUpstreamProvider` ([`src/subshim/providers/subsonic/provider.py:127-149`](../src/subshim/providers/subsonic/provider.py)).
Recorded as a refutation, not as a fix.

The surviving text that implies otherwise is [`README.md:69`](../README.md)
("Playlists (read and write), favourites (star/unstar), ratings, scrobble"),
which names no provider; that sentence is D4, and it is the text to correct, not
the provider.

## Reproducing this run

The commands in "The run" are the whole procedure. To repeat the in-repo
control on Windows, use `scripts/check.ps1`, which runs the ordinary suite and
then `pytest -m conformance -q` from the checkout.

## What this log does not claim

- That the suite is wrong. It passes for both built-in providers, and it is the
  only automated check of the provider surface that exists.
- That the selector should be changed, that a shipped test module should be
  added, or that a separate harness should exist. Those are 3.5.2 decisions.
- That `LocalProvider` is the only provider with D2-shaped behavior: this run
  covered the installed `local` provider only.

## 3.5.3 Yandex pilot

**Scope of this result.** This run proves the installed wheel can serve the
conformance suite to a wheel-only consumer: `subshim/testkit/conformance.py`
now ships in the package, `--conformance` collected 18 tests (nine checks ×
`local` and `subsonic_upstream`), 16 passed, 2 skipped, exit 0, with no checkout
on `sys.path`. That is the question 3.5.1 answered negatively (zero tests,
exit 5); this run answers it positively. It does **not** prove anything about
`yandex`: the suite's provider list is fixed to `["local", "subsonic_upstream"]`
(`src/subshim/testkit/conformance.py:45`), its `provider` fixture `pytest.fail`s
for any other id (`:255`), and no Yandex API call was made — no OAuth token, no
network fixture. `yandex` is registered as an entry point
(`subshim_provider_yandex.provider:YandexProvider`, version `0.1.2` from PyPI)
but no check ran against it. Yandex conformance requires adding fixture wiring
(a config dict and real ids) to the suite and running it against the provider,
which is outside this run. Until then, the deviations below describe the suite's
coverage boundary — not a verdict on `yandex`.

### Environment

| | |
|---|---|
| Commit | `3094129` on `pilot/3.5.3-yandex` (tree = `origin/main` at run time) |
| Version | `0.2.1.dev15` (`git describe` reported `v0.2.1-15-g3094129`) |
| Host | Windows 11, 10.0.26100 |
| Interpreter | CPython 3.12.11 (`uv python install 3.12`; `3.13.15` also on `PATH`, unused) |
| Installer | uv 0.12.3 |
| Run date | 2026-12-16 |

### The run

**1. Build the wheel from a `git archive` export.**

```console
$ git archive -o "$env:TEMP/conf353/src.zip" origin/main   # exit 0, 157 files
$ Expand-Archive ...                                       # same tree, no `.git`
$ $env:SETUPTOOLS_SCM_PRETEND_VERSION = "0.2.1.dev15"
$ python -m build --wheel --outdir "%TEMP%/conf353/dist"
build wheel exit: 0
wheel: subshim-0.2.1.dev15-py3-none-any.whl 106609 bytes
```

Assert: the installed package reports `0.2.1.dev15`, equal to the wheel filename
(`importlib.metadata.version("subshim")` → `0.2.1.dev15`).

**2. Install into a clean virtual environment (CPython 3.12, the CI pin).**

```console
$ uv python install 3.12                          # CPython 3.12.11
$ uv venv --python 3.12 "%TEMP%/conf353/venv"
$ uv pip install --python "...\python.exe" \
      "%TEMP%/conf353/dist/subshim-0.2.1.dev15-py3-none-any.whl" \
      pytest \
      subshim-provider-yandex==0.1.2
install exit: 0
```

The environment holds `subshim 0.2.1.dev15` (from the wheel file, not PyPI),
`pytest 9.2.0`, and `subshim-provider-yandex 0.1.2` from PyPI. Entry points:

```console
[('local', 'subshim.providers.local.provider:LocalProvider'),
 ('subsonic_upstream', 'subshim.providers.subsonic.provider:SubsonicUpstreamProvider'),
 ('yandex', 'subshim_provider_yandex.provider:YandexProvider')]
```

**3. Run the conformance selector from an empty directory.**

```console
$ cd "%TEMP%/conf353/run"                       # empty, outside both repos
$ ...\venv\Scripts\python.exe -m pytest --conformance -v -o addopts=""
```

```
platform win32 -- Python 3.12.11, pytest-9.2.0, pluggy-1.7.0
plugins: anyio-4.16.0, subshim-0.2.1.dev15
collected 18 items

conformance.py::test_conformance_capabilities[local] PASSED
conformance.py::test_conformance_capabilities[subsonic_upstream] PASSED
conformance.py::test_conformance_search[local] PASSED
conformance.py::test_conformance_search[subsonic_upstream] PASSED
conformance.py::test_conformance_get_track_idempotent[local] PASSED
conformance.py::test_conformance_get_track_idempotent[subsonic_upstream] PASSED
conformance.py::test_conformance_open_stream[local] PASSED
conformance.py::test_conformance_open_stream[subsonic_upstream] PASSED
conformance.py::test_conformance_cover_art[local] PASSED
conformance.py::test_conformance_cover_art[subsonic_upstream] PASSED
conformance.py::test_conformance_search_sentinel_is_query_sensitive[local] PASSED
conformance.py::test_conformance_search_sentinel_is_query_sensitive[subsonic_upstream] PASSED
conformance.py::test_conformance_declared_capabilities[local] PASSED
conformance.py::test_conformance_declared_capabilities[subsonic_upstream] PASSED
conformance.py::test_conformance_write[local] PASSED
conformance.py::test_conformance_write[subsonic_upstream] SKIPPED (subsonic_upstream: WRITE is not declared)
conformance.py::test_conformance_delete[local] PASSED
conformance.py::test_conformance_delete[subsonic_upstream] SKIPPED (subsonic_upstream: DELETE is not declared)

======================== 16 passed, 2 skipped in ~5s ========================
EXITCODE=0
```

### Results

| | |
|---|---|
| Collected | 18 items (9 checks × `local`, `subsonic_upstream`) |
| Passed | 16 |
| Skipped | 2 — both `subsonic_upstream`: "WRITE is not declared" (`conformance.py:361`), "DELETE is not declared" (`conformance.py:369`) |
| Exit code | 0 |

Skip classification: "capability not declared" — `subsonic_upstream` declares neither
`WRITE` nor `DELETE`, and `yandex` declares neither either. Expected skips,
consistent with the capability map (`src/subshim/core/provider.py`), not bugs.
No check was collected for `yandex` at all (D1 below), so there are no yandex
passes or failures to report.

### Where this run deviated from the stated procedure

| # | Deviation | Why |
|---|---|---|
| P1 | Wheel built from a `git archive` export of `origin/main` in `%TEMP%`, not in place in the checkout | A sandboxed Python process cannot write under the checkout (`src/subshim.egg-info`, `src/subshim/_version.py`); the exported tree is the same files at the same commit. |
| P2 | `SETUPTOOLS_SCM_PRETEND_VERSION=0.2.1.dev15` | The export has no `.git`, so `setuptools-scm` would fall back to `0.0.0`. The value is `git describe` normalized to PEP 440 (`v0.2.1-15-g3094129` → `0.2.1.dev15`). Asserted: installed version `0.2.1.dev15` == wheel filename. |
| P3 | CPython 3.12.11 via `uv python install 3.12` | Matches the CI interpreter pin (`.github/workflows/ci.yml` pins `3.12`). `3.13.15` on `PATH` was not used; this is in policy, noted for the record. |
| P4 | `uv pip install` of the wheel, `pytest`, and `subshim-provider-yandex==0.1.2` from PyPI into a clean venv | PyPI was reachable this run; the provider was installed from PyPI (`0.1.2`), not from the read-only local reference checkout. |
| P5 | `-o addopts=''` on the conformance invocation | The repository default `addopts` carries `-xvs`, which stops at the first failure; CI passes the same override in its conformance job. |

### Deviations found

| # | Where | What the contract says | What actually happens | Class |
|---|---|---|---|---|
| D1 | `src/subshim/testkit/conformance.py:45,255` | Any provider installed into the environment is conformance-testable via `--conformance` | The suite parametrizates only `local` and `subsonic_upstream`; the `provider` fixture `pytest.fail`s for any other id. `yandex` (`0.1.2` from PyPI) is registered as an entry point but no check ran against it — no Yandex API call was made in this run. | Contract gap / runner limitation: the suite does not discover installed providers; each provider needs fixture wiring (config dict, real ids, and a transport that does not require the provider's OAuth credentials). |
| D2 | `YandexProvider.capabilities` and `get_album` (read-only reference checkout `C:/Workspaces/subshim-provider-yandex/src/subshim_provider_yandex/provider.py:33-41,287-290`) | `GET_ALBUM` is in `_MUST_ANSWER` (`conformance.py:56-65`): a declared capability must answer with data | `YandexProvider` declares `GET_ALBUM` but `get_album` returns `None` (stubbed until `0.2.0` per its own comment). If wired into the suite, `check_get_album` would fail on the empty answer. | Provider bug: declared capability not implemented (pending `0.2.0`). |
| D3 | `conformance.py:361,369` | `WRITE`/`DELETE` checks run for any provider declaring them | `subsonic_upstream` declares neither; both checks skip with "… is not declared". | Expected skip (capability not declared), not a bug. |

### What this log does not claim

- That `yandex` passes or fails conformance: no check ran against it.
- That the suite should auto-discover installed providers or that its fixture should be generic: those are suite-design questions, not deviations from the shipped behavior.
- That `LocalProvider`/`subsonic_upstream` results transfer to `yandex`: same wheel, different provider, different question.

### Reproducing this run

The commands in "The run" are the whole procedure. PyPI must be reachable (it was this run); `subshim-provider-yandex==0.1.2` is installed from PyPI and the reference checkout at `C:/Workspaces/subshim-provider-yandex` is read-only and was not installed from.
