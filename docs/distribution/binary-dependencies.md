# Pinned binary dependencies

`files/binaries.json` pins upstream versions, download URLs, and hashes.
The source repository does not store executables.
`files/manifest.sha256` pins the six final binary payloads and `files/VERSION.txt`.
Both levels are verified before any release ZIP is written.

## Provenance

- Tailscale and tailscaled: official Linux static ARM and ARM64 archives from
  `https://pkgs.tailscale.com/stable/`. Upstream archive checksums are published
  at each download URL with `.sha256` appended.
- hev-socks5-tunnel: upstream
  [GitHub releases](https://github.com/heiher/hev-socks5-tunnel/releases).
  The releases API publishes SHA-256 digests for each asset.
  The module's `arm` helper is the upstream `hev-socks5-tunnel-linux-arm32` asset;
  its `arm64` helper is `hev-socks5-tunnel-linux-arm64`. The `arm32hf` asset is a
  different binary and is not substituted for `arm32`.

## Packaging and offline builds

```sh
sh scripts/build-release.sh --output dist
sh scripts/build-release.sh --offline --output dist
```

The first command downloads missing dependencies to `.binary-cache/`, an ignored
directory. Cache files are named by their pinned SHA-256 hash. Downloads are
checked before being atomically added to the cache; cached files are checked again
on every build. Only the expected regular `tailscale` and `tailscaled` archive
members are read, in memory; archive paths are never extracted into the source tree.

`--offline` refuses to download missing dependencies. The legacy
`--use-existing-binaries` option is an alias for this cache-only mode. Neither
option reads binaries from `files/`. To share a populated cache, copy it to another
machine and pass `--cache-dir /path/to/cache`.

If a cached file fails checksum verification, remove that hash-named file and
retry without `--offline`. A failed download or checksum check never creates a
usable cache entry. Updating an upstream asset without changing its pinned hash
causes a build failure.

The universal, ARM, and ARM64 release ZIPs remain self-contained. Installing a
release requires no dependency download. Package and installed-bundle manifests,
executable modes, timestamps, and ordering retain the existing format, and CI
compares an online build with an offline rebuild for reproducibility.

## Updating dependencies

1. Choose explicit upstream versions and architecture-specific download URLs.
2. Verify the downloads against upstream checksums where published, then update
   their URLs and SHA-256 hashes in `files/binaries.json`.
3. For a Tailscale update, also update `files/VERSION.txt`. Recompute the affected
   binary payload hashes and the version-file hash in `files/manifest.sha256`.
4. Build all three packages, run `scripts/verify-package.py` for each architecture,
   and compare them with an offline rebuild. Commit the metadata changes only.
