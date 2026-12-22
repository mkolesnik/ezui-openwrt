# Releasing and versioning

EZUI uses [Semantic Versioning](https://semver.org/) with `v`-prefixed Git tags:

- Versions are `MAJOR.MINOR.PATCH`, for example `0.1.0` / tag `v0.1.0`.
  Numeric `X.Y.Z` only; pre-release suffixes are not supported yet.
- Before `1.0.0`, new features and breaking configuration changes bump `MINOR`; fixes bump `PATCH`.
- `ezui/__init__.py` is the canonical version source. `pyproject.toml` must match it; unit tests and the release workflow enforce this.
- Never move or reuse a published tag. Publish a new patch version instead.

## Cutting a release

1. Start from a clean, up-to-date `main` branch with CI passing.
2. Run:

   ```sh
   make release VERSION=0.2.0
   ```

   `scripts/release.sh` validates the new version, runs `make verify` and `make test`, updates `ezui/__init__.py` and `pyproject.toml`, creates a `Release v0.2.0` commit, and creates the annotated tag `v0.2.0`. It does not push.
3. Push the commit and tag:

   ```sh
   git push origin main v0.2.0
   ```

4. The [release workflow](../.github/workflows/release.yml) validates the tag against the source version, runs `make verify`, `make test`, and `make dist`, then publishes the GitHub Release.

## Release assets

Each GitHub Release contains:

- `ezui-<version>.tar.gz` — the installable EZUI bundle (code, bundled Python wheels, `LICENSE`, and `build_info.json`)
- `SHA256SUMS` — checksum for the bundle
- `ezui-release.json` — machine-readable release metadata for EZUI self-update:

  ```json
  {
    "schema": 1,
    "version": "0.1.0",
    "tag": "v0.1.0",
    "asset": "ezui-0.1.0.tar.gz",
    "sha256": "<sha256 hex digest>",
    "python": "3.13",
    "commit": "<full git commit SHA>"
  }
  ```

  JSON is used rather than YAML because the router already uses `json` from the Python standard library and `build_info.json` uses the same format.

Disk images and live CD ISOs are not published by the tag workflow. Build them locally with `make install-on-disk` or `make live-cd`.

## CI

[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs `make verify` and `make test` (offline unit and JavaScript checks) plus QEMU-backed `make test-integration` and `make test-browser` on pushes to `main` and pull requests. The E2E job installs QEMU and Playwright Chromium and caches `.local/e2e/templates`; optional Pollinations key tests skip without a key.

The repository must remain public so routers and builders can download release assets and verify releases without credentials.

## Failure handling

- If the release workflow fails after the tag is pushed, inspect the workflow log and rerun the failed job from the tag if the fix is only in CI or the build environment.
- If the tagged source itself is wrong, publish a new patch release with the fix. Delete a release/tag only before any router or user has consumed it, and never move an existing tag to a different commit.
- If you need to rebuild an unchanged release, rerun the workflow rather than re-tagging.
