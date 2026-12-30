# Cutting a release

Subshim is published to PyPI from GitHub tags using [trusted
publishing](https://docs.pypi.org/trusted-publishers/) with OIDC — no API token
is stored in GitHub.

## Cutting a release

1. On `main`, create and push an annotated tag matching `v*`:

   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```

2. The [release workflow](../.github/workflows/release.yml) runs automatically:
   - builds the sdist and wheel with `python -m build`
   - runs `twine check dist/*` to validate metadata
   - publishes to PyPI via [pypa/gh-action-pypi-publish](https://github.com/pypa/gh-action-pypi-publish)
     using OIDC (`id-token: write`, `environment: pypi`)

3. The version is derived from the tag by [setuptools-scm](https://github.com/pypa/setuptools-scm)
   (`v0.2.0` -> `0.2.0`). See `pyproject.toml` `[tool.setuptools_scm]`.

### Docker release image build

The Docker image build does not copy `.git` into the context, so setuptools-scm
cannot derive the version from a tag there. The `Dockerfile` builder stage sets
`SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SUBSHIM` from the build argument
`SUBSHIM_VERSION` (default `0.0.0`) so a plain `docker build` keeps working.
For a release image, pass the version explicitly:

```bash
docker build --build-arg SUBSHIM_VERSION=0.2.0 -t subshim:0.2.0 .
```

Without `--build-arg`, the image is tagged with the fallback version `0.0.0`,
which must not be mistaken for a release.

The startup banner's `commit` line comes from the `SUBSHIM_COMMIT` build
argument (default `unknown`); the release-image workflow passes the git sha:

```bash
docker build --build-arg SUBSHIM_VERSION=0.2.0 \
  --build-arg SUBSHIM_COMMIT=$(git rev-parse --short HEAD) -t subshim:0.2.0 .
```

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

After the workflow finishes, check:

- [PyPI project page](https://pypi.org/project/subshim/) shows the new version.
- `pip install subshim==0.2.0` installs successfully.
- Wheel and sdist provenance: `subshim --version` prints
  `Subshim <version> (commit <sha>)`, and
  `python -c "import subshim._version as v; print(v.__commit_id__)"` equals
  `git rev-parse v<version>^{commit}`. The sdist's
  `src/subshim/_version.py` carries the same SHA, and rebuilding from the
  sdist keeps it from `scm_version.json`; a source tree without `.git` or SCM
  metadata builds with the explicit fallback version `0.0.0` and commit id
  `None`/`unknown`, never a build failure. `uv run twine check dist/*`
  validates both distributions' metadata.

After the publish run is green, install the published version with the testkit
extra plus all catalogue providers pinned from PyPI into a fresh venv in an
empty temp directory (no checkout of this project on disk):

```bash
work=$(mktemp -d)
venv=$(mktemp -d)/venv
python -m venv "$venv"
"$venv/bin/pip" install "subshim[testkit]==<version>" \
  subshim-provider-yandex==0.6.5 \
  subshim-provider-kion==0.2.2 \
  subshim-provider-zvuk==0.2.0
cd "$work"
"$venv/bin/pytest" --conformance -v -o addopts=''
```

The providers resolve from the index and appear in the conformance run.
External-provider checks skip when no transport is available, so the passing
baseline is 21 passed / 33 skipped (observed in PR #507); no provider tokens
are needed and no provider API calls are made. Exit 0 is the gate. The release
is done when that passes and its output is linked on the release item, not
when the workflow is green. The provider guide explains what the run proves
and what its other exit codes mean:
[provider-template.md](provider-template.md#5-conformance-testing-with-the-testkit-extra).

## What a release PR may contain

`src/subshim/_version.py` is generated at build time by setuptools-scm and is never committed; the version comes from the tag. Before approving, check that the file is absent on `origin/main` and on the head (`git ls-tree`), and that `uv build` produces the tag's version rather than a value written into a file. The CHANGELOG section goes under `## [Unreleased]`, never above it.

## A tag is cut once, from a verified head

Create the tag in its own step, from a green `origin/main` head, after the release PR merges and the built version is verified. Never cut it as part of a multi-PR batch. A pushed tag is never deleted or moved: if a tag is wrong, publish the next patch version. Record the tag's SHA on the release item before pushing it.
