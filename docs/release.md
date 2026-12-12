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

2. The [release workflow](.github/workflows/release.yml) runs automatically:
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
