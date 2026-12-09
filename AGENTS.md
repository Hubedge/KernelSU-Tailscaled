# Repository guidance

KernelSU-Tailscaled packages the official Tailscale engine with an Android
module integration. Keep changes within the requested scope and treat persistent
identity, runtime ownership, and user-selected lifecycle state as safety
boundaries.

## Core constraints

- Preserve existing identity and configuration during installation, engine
  updates, and recovery.
- Change only processes, files, and network resources owned by this module.
- Verify a complete runtime bundle before activating it; do not execute an
  unverified staged candidate.
- Keep legacy identity migration explicit and copy-only. Keep WebUI actions on
  the fixed controller allowlist.
- Preserve honest health reporting: an inconclusive ownership or health check
  must not be presented as proof of success or process exit.
- Respect a later stop or disable when recovering interrupted work.

## Working in this repository

- Runtime shell code is under `tailscale/scripts/`; lifecycle and package
  entrypoints are at the repository root and under `scripts/`.
- The WebUI source is `webroot-src/`. Rebuild the committed `webroot/` after
  frontend changes; CI checks that it matches the source build.
- Binary versions and upstream hashes are pinned in `files/binaries.json`;
  installed payload hashes are recorded in `files/manifest.sha256`.
- Before building a changed module for flashing, bump both `version` and
  `versionCode` in `module.prop`, using a strictly larger `versionCode` so the
  manager accepts the upgrade. Update the release identity test and changelog.
- Put builds delivered to the user in the project's `dist/` directory and link
  those files. Temporary directories are fine for internal verification builds.
- Build and verification commands are maintained in
  [`docs/development.md`](docs/development.md). Read it when changing runtime,
  frontend, binary pins, packaging, or release workflows.
- Read [`docs/usage.md`](docs/usage.md) when changing user-visible lifecycle,
  configuration, migration, or networking behavior.

## Documentation

Update the authoritative user, development, changelog, or release document when
a change affects it. Prefer editing an existing document to adding another.
Keep lasting behavior and contributor guidance; keep temporary plans and
investigation notes out of maintained docs. Use source code and configuration
as the authority for facts they already encode, and keep device verification
claims tied to the exact tested artifact.
