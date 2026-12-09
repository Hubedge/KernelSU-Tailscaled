# Releasing

The current workflow builds and verifies tagged versions, then publishes a
GitHub release automatically after the configured gates pass. It does not stop
at a draft for manual publication.

## Prepare a version

Automated tests and package validation establish artifact checks, not real-device
compatibility. Keep claims bounded to the exact version, artifact, and tests
performed.

1. Update `version` and `versionCode` in `module.prop`. Every separately published
   version, including prereleases, needs a strictly larger `versionCode`.
   For example, `2.1.1` can use `20100001` after `2.1.0` / `20100000`.
2. Update `tests/test_metadata.py` to match the new release identity and add the
   user-facing changes to `CHANGELOG.txt`.
3. Run the checks and build packages described in
   [development](../development.md#tests-and-builds). Review the exact candidate
   ZIPs before publication.
4. Obtain maintainer acceptance for the exact tested version. Install the
   candidate on a device when device validation is part of the release claim;
   record the observed results. Reboot tests require explicit authorization.

## Tag and publish

For a stable release, set the repository variable `STABLE_RELEASE_APPROVED=true`
only after acceptance. Commit and push the prepared source, then tag that commit
with `v` followed by the exact `module.prop` version:

```sh
git push origin main
git tag v2.1.1
git push origin v2.1.1
```

The tag workflow runs the checks, builds universal, ARM, and ARM64 packages in
`dist/` on the GitHub Actions Ubuntu runner, and verifies reproducible bytes.
It uploads the ZIPs as a workflow artifact. The publishing job downloads those
verified artifacts into its own `dist/`, checks their provenance, uploads them
to a draft, verifies their digests, and publishes the release. The final release
must be immutable, and
GitHub asset verification must pass. The job uses the `source-release`
environment; any protection rules configured there apply.

For a new version, the release body is prefilled from `CHANGELOG.txt`. Edit the
final notes on the GitHub release page. Release notes can be edited after
publication; immutable tags and assets cannot.

Reset `STABLE_RELEASE_APPROVED=false` after publication so acceptance of one
version does not enable later stable tags. Prerelease tags such as
`v2.2.0-beta.1` are marked as prereleases and do not require that stable-release
variable, but still require maintainer acceptance before tagging.

To resume failed publication, run **Publish Verified Source Release** with the
original tag and successful build run ID. Do not move a published tag or replace
its assets. A corrected package needs a new version and higher `versionCode`.

## One-time repository and catalog setup

KernelSU Modules reads releases directly from the public source repository.
For `Hubedge/Tailscale-KSU`, enable release immutability before publishing.
The workflow can verify this setting with `SOURCE_RELEASE_READ_TOKEN`, or an
administrator can confirm it with `SOURCE_IMMUTABILITY_CONFIRMED=true`.

Install the KernelSU Modules GitHub App for the repository and commit
`module.yaml` to the default branch. Its `release.assetPattern` selects the
universal ZIP; architecture-specific packages remain available on GitHub.

Publish the accepted release by uploading all assets to a draft before making
it public. A valid immutable release must exist before Portal submission.
Run `.github/workflows/catalog-check.yml` against the published stable tag,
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
