# Development

## Tests and builds

Run the Python runtime, install, package, and release tests from the repository
root with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv run --locked pytest -n 4
```

uv selects Python from `.python-version`, downloads it if needed, and creates
`.venv` with the development dependencies pinned in `uv.lock`. CI runs the same
command; `--locked` fails if the lockfile needs updating. After deliberately
changing dependencies in `pyproject.toml`, run `uv lock` and commit both files.

The full suite runs on four pytest-xdist workers. Runtime tests use separate
temporary state directories and ephemeral ports; keep new fixtures isolated so
they can run concurrently. Use `uv run --locked pytest` for serial debugging.
Pytest runs quietly by default and captures test output. Use
`uv run --locked pytest -vv` for individual test names, `-s` for live output, or
a test path or `-k EXPRESSION` to select cases. Use plain assertions, fixtures for
setup and cleanup, and parametrization for independent cases when adding Python
tests.

Run frontend checks and rebuild the committed WebUI:

```sh
cd webroot-src
npm ci
npm run typecheck
npm test
npm run build
npm run test:browser
cd ..
```

Build and verify release packages:

```sh
sh scripts/build-release.sh --output dist
python3 scripts/verify-package.py --zip dist/Tailscale-KSU-vVERSION.zip --arch all
```

Use the exact generated ZIP name and matching architecture (`all`, `arm`, or
`arm64`). The build and verification scripts need only standard-library Python;
uv manages the test environment. Runtime and lifecycle behavior tests need Linux
or WSL; Windows-only unit runs skip those cases. CI also checks shell syntax,
ShellCheck, browser behavior, all three package variants, and reproducible
package bytes.

## Binary dependencies

`files/binaries.json` pins upstream versions, download URLs, and archive hashes.
`files/manifest.sha256` pins the final payloads and `files/VERSION.txt`.
Executables are not stored in Git. The build fetches and verifies dependencies
into the ignored `.binary-cache/` directory; packages include binaries for
offline installation.

After a successful online build, build from verified cache without network:

```sh
sh scripts/build-release.sh --offline --output dist
```

Use `--cache-dir PATH` to choose a separate cache. For provenance, pin updates,
and cache recovery, see [binary dependencies](distribution/binary-dependencies.md).

## Documentation upkeep

Update `CHANGELOG.txt` for user-visible unreleased changes. The publisher uses it
to prefill the GitHub release body; maintain final release notes on the GitHub
release page. Record device results in a verification file only when the exact
artifact, evidence, and limitations are useful beyond the change itself.

The version bump, tagging, publication, and catalog submission steps are in
[`distribution/release-acceptance.md`](distribution/release-acceptance.md).
KernelSU catalog metadata lives in `module.yaml`. Its asset pattern selects the
universal ZIP from releases that also contain architecture-specific packages.
Catalog metadata stays in the repository and is not included in module ZIPs.
Package verification checks ZIP limits, payload hashes, and installed bundle
manifests; draft preparation checks build provenance and release assets, and the
publication workflow verifies immutable release state and asset attestations.
Catalog listing and later synchronization use this repository's releases directly.
