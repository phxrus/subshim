# Cutting a release

Subshim is published to PyPI from GitHub tags using [trusted
publishing](https://docs.pypi.org/trusted-publishers/) with OIDC — no API token
is stored in GitHub.

## Cutting a release

1. On `main`, create and push an annotated tag matching `v*`:

   ```bash
   git tag -a "v<version>" -m "v<version>"
   git push origin "v<version>"
   ```

2. The [release workflow](../.github/workflows/release.yml) runs automatically:
   - builds the sdist and wheel with `python -m build`
   - runs `twine check dist/*` to validate metadata
   - publishes to PyPI via [pypa/gh-action-pypi-publish](https://github.com/pypa/gh-action-pypi-publish)
     using OIDC (`id-token: write`, `environment: pypi`)
   - after PyPI publish succeeds, ensures the GitHub Release for the tag
     exists and uploads the release assets: the wheel, the sdist and a
     generated `SHA256SUMS`. If the release does not exist yet, the workflow
     (not a manual step) creates it, taking the release body from the matching
     `CHANGELOG.md` section when present or a minimal fallback body otherwise.
     Assets are uploaded with `gh release upload --clobber` using the
     workflow's `GITHUB_TOKEN`; `contents: write` is scoped to this job and
     `id-token: write` stays for PyPI. Re-running the workflow is idempotent:
     the existing release is reused and assets are replaced in place.

3. The version is derived from the tag by [setuptools-scm](https://github.com/pypa/setuptools-scm)
   (`v<version>` -> `<version>`). See `pyproject.toml` `[tool.setuptools_scm]`.

### Docker release image build

The Docker image build does not copy `.git` into the context, so setuptools-scm
cannot derive the version from a tag there. The `Dockerfile` builder stage sets
`SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SUBSHIM` from the build argument
`SUBSHIM_VERSION` (default `0.0.0`) so a plain `docker build` keeps working.
For a release image, pass the version explicitly:

```bash
docker build --build-arg SUBSHIM_VERSION=<version> -t subshim:<version> .
```

Without `--build-arg`, the image is tagged with the fallback version `0.0.0`,
which must not be mistaken for a release.

The startup banner's `commit` line comes from the `SUBSHIM_COMMIT` build
argument (default `unknown`); the release-image workflow passes the git sha:

```bash
docker build --build-arg SUBSHIM_VERSION=<version> \
  --build-arg SUBSHIM_COMMIT=$(git rev-parse --short HEAD) -t subshim:<version> .
```

The [release-image workflow](../.github/workflows/release-image.yml) runs on
`v*.*.*` tag pushes and pushes one multi-arch manifest list
(linux/amd64, linux/arm64) under exactly three tags, all pointing at the same
digest:

| Tag | Policy |
|---|---|
| `X.Y.Z` | Primary version tag, with the leading `v` stripped; matches the PyPI version and the pull lines in the docs. |
| `vX.Y.Z` | Compatibility alias for the same digest, kept so existing pulls of `vX.Y.Z` keep working. |
| `latest` | Most recent `v*.*.*` tag push. Mutable; pin `X.Y.Z` for reproducible deployments. |

No other tags are pushed. The workflow normalizes `SUBSHIM_VERSION` to
`X.Y.Z` (leading `v` stripped) so the in-image version equals the PyPI
version, and sets these OCI labels via `docker/build-push-action`:

- `org.opencontainers.image.title` = `Subshim`
- `org.opencontainers.image.description` = project description
- `org.opencontainers.image.version` = `X.Y.Z`
- `org.opencontainers.image.revision` = tagged commit SHA
- `org.opencontainers.image.source` = repository URL
- `org.opencontainers.image.licenses` = `MIT`

A manual `workflow_dispatch` run builds the image without publishing
(`push: false`). Existing image tags and digests are never rewritten or
retagged (for example, the `v1.11.0` image keeps its original tags); a
workflow change is verified at the next tag push.

## One-time PyPI trusted-publisher configuration (owner only)

Before the first release, the repository owner must add a trusted publisher on
PyPI once. This cannot be done by the CI workflow or by a bot.

In PyPI, for project `subshim`, add a trusted publisher with:

| Field | Value |
|---|---|
| Project name | `subshim` |
| Owner / repository | `phxrus/subshim` |
| Workflow filename | `.github/workflows/release.yml` |
| Environment name | `pypi` |

After this, every push of a `v*` tag publishes to PyPI automatically. No secrets
or tokens are needed in GitHub.

## Verifying a release

After the release workflow finishes, work through this checklist. Commands are
copyable as-is with `<version>` replaced by the released version without the
leading `v` (for example `1.12.0`).

- [ ] **PyPI metadata and install**: the
  [PyPI project page](https://pypi.org/project/subshim/) shows `<version>`,
  and the published package installs cleanly:

  ```bash
  python -m pip install "subshim==<version>"
  python -c "import importlib.metadata as m; print(m.version('subshim'))"
  ```

  The printed version equals `<version>`. `uv run twine check dist/*`
  validates both distributions' metadata.

- [ ] **Wheel commit id**: `subshim --version` prints
  `Subshim <version> (commit <sha>)`, and the commit id in the installed wheel
  equals the tagged commit:

  ```bash
  subshim --version
  python -c "import subshim._version as v; print(v.__commit_id__)"
  git rev-parse "v<version>^{commit}"
  ```

  All three report the same SHA. The sdist's `src/subshim/_version.py`
  carries the same SHA, and rebuilding from the sdist keeps it from
  `scm_version.json`; a source tree without `.git` or SCM metadata builds
  with the explicit fallback version `0.0.0` and commit id `None`/`unknown`,
  never a build failure.

- [ ] **GitHub Release assets and checksums**: the release workflow (not a
  manual step) creates the GitHub Release for the tag and uploads the wheel,
  the sdist and `SHA256SUMS`:

  ```bash
  gh release view "v<version>" --repo phxrus/subshim
  gh release view "v<version>" --repo phxrus/subshim --json assets --jq '.assets[].name'
  ```

  The asset list shows `subshim-<version>-py3-none-any.whl`,
  `subshim-<version>.tar.gz` and `SHA256SUMS`. `SHA256SUMS` is standard
  `sha256sum` output for the wheel and sdist:

  ```bash
  work=$(mktemp -d)
  gh release download "v<version>" --repo phxrus/subshim --dir "$work"
  (cd "$work" && sha256sum -c SHA256SUMS)
  ```

  **sha256 is a convenience, not a security boundary**: trust comes from the
  GitHub Release/tag/provenance, not the checksum file.

- [ ] **Docker image tags and OCI labels**: `X.Y.Z` (`<version>`) and
  `vX.Y.Z` (`v<version>`) resolve to the same digest, and `latest` points at
  that digest when this was the most recent tag push:

  ```bash
  docker buildx imagetools inspect "ghcr.io/phxrus/subshim:<version>"
  docker buildx imagetools inspect "ghcr.io/phxrus/subshim:v<version>"
  docker buildx imagetools inspect "ghcr.io/phxrus/subshim:latest"
  ```

  Inspect the image config for the OCI labels (`--format '{{json .Image}}'`,
  or `docker inspect` after pulling):

  ```bash
  docker buildx imagetools inspect "ghcr.io/phxrus/subshim:<version>" \
    --format '{{json .Image}}'
  ```

  `org.opencontainers.image.version` = `<version>`, `.revision` = the tag
  commit, `.source` = the repository URL, `.licenses` = `MIT`, plus `.title`
  and `.description`.

- [ ] **Clean-venv conformance gate**: after the publish run is green, install
  the published version with the testkit extra plus all catalogue providers
  pinned from PyPI into a fresh venv in an empty temp directory (no checkout
  of this project on disk):

  ```bash
  work=$(mktemp -d)
  venv=$(mktemp -d)/venv
  python -m venv "$venv"
  "$venv/bin/pip" install "subshim[testkit]==<version>" \
    subshim-provider-yandex==0.6.8 \
    subshim-provider-kion==0.2.4 \
    subshim-provider-zvuk==0.3.1
  cd "$work"
  "$venv/bin/pytest" --conformance -v -o addopts=''
  ```

  The providers resolve from the index and appear in the conformance run.
  External-provider checks skip when no transport is available, so the passing
  baseline is 21 passed / 33 skipped (observed in PR #507); no provider tokens
  are needed and no provider API calls are made. Exit 0 is the gate. The
  release is done when that passes and its output is linked on the release
  item, not when the workflow is green. The provider guide explains what the
  run proves and what its other exit codes mean:
  [provider-template.md](provider-template.md#5-conformance-testing-with-the-testkit-extra).

### Pre-release dry checks on the release-prep PR

Before a tag exists, a release-prep PR on `main` can be dry-checked without
publishing anything:

```bash
uv build
uv run twine check dist/*
```

Install the built wheel in a fresh venv and confirm `subshim --version` prints
the release-prep head's commit id. The
[release-image workflow](../.github/workflows/release-image.yml) can be
triggered with `workflow_dispatch` to confirm the image builds; it runs with
`push: false` and publishes nothing. These dry checks supplement, never
replace, the post-release checklist above: the `X.Y.Z`/`vX.Y.Z` image tags,
GitHub Release assets and PyPI install are only verified at the next tag.

## Release record

The GitHub Release is created by the release workflow (not manually by the
release item or owner); the release record is written after verification and
includes:

- annotated tag object SHA and the commit it points at
- CI run id (7/7 green including `windows`) and release workflow run id
  (including the GitHub Release assets step)
- PyPI filenames and sha256 hashes for the wheel and sdist
- GitHub Release URL and asset names from `gh release view` (wheel, sdist,
  `SHA256SUMS`)
- image digest for `X.Y.Z`/`vX.Y.Z`/`latest` and the OCI labels check result
- clean-venv conformance run output link

## What a release PR may contain

`src/subshim/_version.py` is generated at build time by setuptools-scm and is never committed; the version comes from the tag. Before approving, check that the file is absent on `origin/main` and on the head (`git ls-tree`), and that `uv build` produces the tag's version rather than a value written into a file. The CHANGELOG section goes under `## [Unreleased]`, never above it.

## A tag is cut once, from a verified head

Create the tag in its own step, from a green `origin/main` head, after the release PR merges and the built version is verified. Never cut it as part of a multi-PR batch. A pushed tag is never deleted or moved: if a tag is wrong, publish the next patch version. Record the tag's SHA on the release item before pushing it. Published image tags and digests are equally immutable: never rewrite or retag an existing version's image; if an image is wrong, publish the next patch version.
