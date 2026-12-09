# Release acceptance

Automated tests and package validation establish artifact checks, not real-device
compatibility. Keep claims bounded to the exact version, artifact, and tests
performed.

Before publication:

1. Run the repository test/build checks and verify all release ZIPs.
2. Install the exact candidate artifact on the intended device when device
   validation is part of the release claim. Record identity/configuration
   preservation, observed health, and connectivity results.
3. Request and record maintainer acceptance for the exact tested version.
   Reboot tests require explicit reboot authorization.
4. Publish only after acceptance. Tag-triggered publication is subject to the
   same gate.

Source releases and KernelSU store distribution are separate publication steps.
Store publication additionally requires store approval and the protected
environment, scoped token, and enable switch described in
`.github/workflows/store-publish.yml`. The store workflow publishes one
universal ZIP from a previously verified immutable stable source release.
