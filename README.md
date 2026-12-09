[![Latest stable release](https://img.shields.io/github/v/release/Hubedge/Tailscale-KSU?color=blue)](https://github.com/Hubedge/Tailscale-KSU/releases/latest)
[![Build checks on main](https://github.com/Hubedge/Tailscale-KSU/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/Hubedge/Tailscale-KSU/actions/workflows/release.yml?query=branch%3Amain)
[![Open issues](https://img.shields.io/github/issues/Hubedge/Tailscale-KSU)](https://github.com/Hubedge/Tailscale-KSU/issues)

# Tailscale for KSU

Run the official Tailscale daemon on rooted Android without occupying Android's
VPN slot. This KernelSU-first module provides an isolated runtime, local status
dashboard, lifecycle controls, and verified Tailscale engine updates.

Designed for better battery life and reliability, with event-driven monitoring,
an on-demand web panel, and automatic recovery that respects Stop and Disable.

## Compatibility

| Item | Value |
| --- | --- |
| Module ID | `tailscale-ksu` |
| Architectures | ARM and ARM64 |
| Primary manager | KernelSU with WebUI support |
| Persistent data | `/data/adb/tailscale-ksu` |
| Legacy ID | `magisk-tailscaled` |
| Legacy data | `/data/adb/tailscale` (read only during explicit migration) |

Device testing targets the maintainer's OnePlus PKX110 and Xiaomi nezha. Package
validation and host tests do not establish broad Android, Magisk, APatch, or
userspace-tunnel compatibility. See the
[release notes](https://github.com/Hubedge/Tailscale-KSU/releases) and
their linked verification records for tested scope.

## Install

1. Download the universal ZIP, or an ARM64 ZIP, from the
   [latest stable release](https://github.com/Hubedge/Tailscale-KSU/releases/latest).
2. Install it through KernelSU Manager or `ksud module install ZIP`.
3. Open the module dashboard and use the official local panel to sign in.

The installer verifies and activates the complete runtime. Existing
`tailscale-ksu` login state and configuration are preserved. No post-install patch
or Android reboot is required. Reopen an already-open Details page after
installing to load its updated assets.

For an old `magisk-tailscaled` login, stop and disable the old module first, then
use **Migrate legacy identity** in the new module. Migration is explicit,
copy-only, and leaves the old data untouched. See the
[usage guide](docs/usage.md#legacy-migration).

## Use and updates

The dashboard reports runtime status and health; local checks do not prove
end-to-end peer reachability. Native Android mode defaults to
`NETFILTER_MODE=off`. Subnet and exit routes therefore need separately configured
forwarding/NAT, or an explicit choice to enable upstream netfilter management.
The full configuration reference, route implications, and troubleshooting steps
are in the [usage guide](docs/usage.md).

To update Tailscale, open **Tailscale engine update**, check for an official
stable version, download and verify it, then explicitly apply it. Applying briefly
restarts the service while preserving login and settings; it does not reboot
Android.

## Development

Start with [AGENTS.md](AGENTS.md) for repository-specific constraints and
verification pointers. The [development guide](docs/development.md) covers tests,
WebUI builds, package creation, and pinned binary updates. Release history is in
[CHANGELOG.txt](CHANGELOG.txt).

## Credits and license

- [Tailscale](https://github.com/tailscale/tailscale): official daemon and CLI.
- [KernelSU](https://github.com/tiann/KernelSU): root manager and WebUI bridge.
- [hev-socks5-tunnel](https://github.com/heiher/hev-socks5-tunnel): userspace helper.
- [WayneShao/KernelSU-Tailscaled](https://github.com/WayneShao/KernelSU-Tailscaled):
  upstream KernelSU module integration.
- [ryukora/Magisk-Tailscaled](https://github.com/ryukora/Magisk-Tailscaled),
  ANASFANANI, and prior contributors: original module and retained history.

This project builds on those modules, bundles official upstream Tailscale
binaries, and maintains the Android integration. It is not an official Tailscale
or KernelSU product.

The module's code is licensed under [BSD-3-Clause](LICENSE). Bundled Tailscale
and hev binaries retain their respective licenses in
[THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt). See [NOTICE](NOTICE) and
`webroot/licenses` for WebUI dependency notices and licenses.
