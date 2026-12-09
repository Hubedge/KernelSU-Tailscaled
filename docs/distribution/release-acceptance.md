# Releasing

The tag workflow builds and verifies packages, then prepares a draft GitHub
release. The maintainer reviews that specific release and clicks **Publish
release** to approve distribution. This applies to stable and prerelease tags.

## Prepare a version

Automated tests and package validation establish artifact checks, not real-device
compatibility. Keep claims bounded to the exact version, artifact, and tests
performed.

1. Update `version` and `versionCode` in `module.prop`. Every separately published
   version, including prereleases, needs a strictly larger `versionCode` than the
   previous release.
   For example, `2.1.1` can use `20100001` after `2.1.0` / `20100000`.
2. Add the user-facing changes to `CHANGELOG.txt`.
3. Run the checks and build packages described in
   [development](../development.md#tests-and-builds). Review the exact candidate
   ZIPs before publication.
4. Obtain maintainer acceptance for the exact tested version. Install the
   candidate on a device when device validation is part of the release claim;
   record the observed results. Reboot tests require explicit authorization.

## Tag and publish

Commit and push the prepared source, then tag that commit with `v` followed by
the exact `module.prop` version:

```sh
git push origin main
git tag v2.1.1
git push origin v2.1.1
```

The tag workflow runs the checks, builds universal, ARM, and ARM64 packages in
`dist/` on the GitHub Actions Ubuntu runner, and verifies reproducible bytes.
It uploads each ZIP as a separate workflow artifact so each variant can be
downloaded individually. The preparation job downloads those
verified artifacts into its own `dist/`, checks their provenance, uploads them
to a draft, and verifies their digests. The preparation job uses the
`source-release` environment; any protection rules configured there apply.

Open the draft on the GitHub Releases page after **Prepare Verified Source
Release** succeeds. Review the three ZIPs and edit the final notes, initially
prefilled from `CHANGELOG.txt`. Retries preserve those edits. Complete any
remaining acceptance checks against these exact assets before publishing.

Confirm that stable releases are marked as the latest release and prerelease
tags such as `v2.2.0-beta.1` are marked as prereleases. Click **Publish release**
when ready. This action replaces the former `STABLE_RELEASE_APPROVED` variable,
which can be removed from repository settings.

Publication triggers **Verify Published Source Release**, which checks the
published state, prerelease status, immutability, asset digests, and GitHub asset
attestations. Check that this workflow succeeds. These checks occur after the
release becomes public; they do not delay KernelSU synchronization. Release notes
remain editable after publication; immutable tags and assets cannot be changed.

To resume failed draft preparation, run **Prepare Verified Source Release** with
the original tag and successful build run ID. It checks existing assets before
uploading only missing files to a draft, and leaves a complete published release
unchanged. It fails on conflicting assets rather than replacing them. Build
artifacts expire after 14 days; if needed, rerun the original tag build to obtain
a new successful run ID for the same commit.

To retry publication verification, rerun the failed workflow or run **Verify
Published Source Release** with the published tag. Do not move a published tag
or replace its assets. A corrected package needs a new version and higher
`versionCode`.

## One-time repository and catalog setup

KernelSU Modules reads releases directly from the public source repository.
For `Hubedge/Tailscale-KSU`, enable release immutability before publishing.
The workflow can verify this setting with `SOURCE_RELEASE_READ_TOKEN`, or an
administrator can confirm it with `SOURCE_IMMUTABILITY_CONFIRMED=true`.

Install the KernelSU Modules GitHub App for the repository and commit
`module.yaml` to the default branch. Its `release.assetPattern` selects the
universal ZIP; architecture-specific packages remain available on GitHub.

Publish an accepted stable draft using the procedure above,
then pass Precheck and Submit in the
[KernelSU Developer Portal](https://developers.kernelsu.org/docs/getting-started).
The submitting GitHub account must be at least one year old. Initial listing
requires review. After listing, new eligible stable releases and the manager's
catalog-hosted update feed synchronize automatically; no repeat submission is
needed. Prereleases are recorded but are not offered as stable updates.

The catalog-hosted update feed becomes available after listing with a valid
stable release. No separate distribution repository or store write token is
needed. Repository administration, App installation, and Portal submission
require the maintainer's GitHub account.
