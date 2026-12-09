# Usage

## Configuration

The module reads `/data/adb/tailscale-ksu/config/module.conf` as data, not
shell code. Defaults are created at install:

```ini
MODE=native
TUN_NAME=tailscale0
TAILSCALE_PORT=41641
WEB_LISTEN=127.0.0.1:8088
WEB_AUTOSTART=false
NETFILTER_MODE=off
SOCKS_LISTEN=127.0.0.1:1055
CONTROL_PROXY=
DEVICE_HOSTNAME=
RESTART_BACKOFF_MAX=60
```

- `MODE` selects `native` or explicitly configured `userspace`; interface
  failure does not silently change modes.
- `NETFILTER_MODE=off` is the Android native default. It avoids upstream
  firewall management; advertised subnet and exit routes then require separately
  configured forwarding/NAT. Set it to `on` to opt into upstream netfilter
  management at the next restart. Userspace mode and non-Android hosts retain
  their Tailscale preferences.
- `CONTROL_PROXY` optionally configures a loopback HTTP/SOCKS5 proxy for
  control-plane requests; it does not proxy direct WireGuard traffic.
- `WEB_AUTOSTART=false` starts the official loopback panel when opened from the
  dashboard. Set it to `true` for boot-time panel startup.
- `TUN_NAME`, `TAILSCALE_PORT`, `WEB_LISTEN`, `SOCKS_LISTEN`,
  `DEVICE_HOSTNAME`, and `RESTART_BACKOFF_MAX` configure the interface,
  listeners, initial hostname, and bounded recovery backoff.

Restart the module after changing configuration. Existing identity preferences
are preserved; fresh identities start with DNS, subnet routes, and exit routing
disabled. With netfilter off, advertised routes do not gain forwarding/NAT
automatically.

The legacy `SUPERVISOR_INTERVAL` and `SUMMARY_INTERVAL` keys are validated for
configuration compatibility and otherwise ignored; they schedule no periodic
checks.

## Lifecycle

An enabled module starts at boot. The KernelSU switch and Action button control
the module and runtime together. Stop revokes automatic recovery permission;
explicit Restart resumes the service. Unexpected owned-process exits trigger
bounded recovery, stopping after five attempts until an explicit Restart.

The dashboard reports lifecycle, owned processes, interface and applicable
routes, upstream health warnings, preferences, and runtime versions separately.
Local health checks cannot establish end-to-end peer connectivity.

The manager description refreshes on lifecycle actions and Tailscale backend or
local-node changes, including login and address assignment. A notification
subscriber waits between events; no periodic summary probe runs. Its processes
stop with the daemon, and its CLI uses bounded recovery after unexpected exits.
The timestamp changes only when the displayed description changes.

The address field shows the current IPv4 address when the upstream backend is
running, or a condition such as `login required`, `device approval required`,
`Tailscale starting`, `Tailscale stopped`, or `no IPv4 address`. `status unavailable`
means the bounded status query failed, timed out, or returned an invalid reply;
`engine unavailable` and `CLI unavailable` identify selection or executable
problems. These conditions are separate from service lifecycle. `UI ready` in
this description indicates the local daemon socket exists; the dashboard reports
the official web panel separately. If notification processes are unavailable,
the dashboard reports a warning and an explicit Restart restores the subscriber.

The controller is available at:

```text
/data/adb/modules/tailscale-ksu/control.sh
```

Supported actions include `start`, `stop`, `restart`, `enable`, `disable`,
`toggle`, `status`, `status-json`, `logs`, `web-restart`, `web-stop`,
`diagnostics`, `migration-status`, `migrate-legacy`, and `apply-staged`.
Diagnostics may contain device or network names.

## Tailscale commands

From a root shell, invoke the module's private launcher:

```sh
su
/data/adb/modules/tailscale-ksu/tailscale.sh status
/data/adb/modules/tailscale-ksu/tailscale.sh up
/data/adb/modules/tailscale-ksu/tailscale.sh ping my-server
```

The launcher selects the active module's engine, including separately applied
engine updates, and supplies the module socket. It preserves interactive input,
output, and exit codes, with no command timeout. Version leases protect files
used by a running command during updates and cleanup.

CLI calls do not start or enable the module. `version` and `help` work with the
module stopped; commands requiring the daemon report upstream connection errors
when it is unavailable. Use `control.sh start` or `control.sh restart` explicitly
when needed. Socket overrides (`--socket` or `-socket`) are rejected.

For a shorter command, define this function in your root shell or its startup
configuration:

```sh
tailscale() {
  /data/adb/modules/tailscale-ksu/tailscale.sh "$@"
}
```

The module does not edit shell configuration, install a global command, or add
a system mount. It retains `skip_mount` and does not configure SUSFS.

## Legacy migration

Migration applies only to retained data from the retired `magisk-tailscaled`
module ID. Existing `tailscale-ksu` installations upgrade normally and
need no migration.

1. Stop the legacy service explicitly and disable its module. Do not run an old
   uninstall script that deletes its identity.
2. Install the new module and invoke **Migrate legacy identity** in its
   dashboard, or run `control.sh migrate-legacy`.
3. Migration verifies that old and new daemons and watchers are stopped, then
   copies identity and validated configuration. It does not move, delete,
   replace, or log legacy state. An existing destination or unrelated
   configuration stops the operation.
4. Enable the new module explicitly after migration. Migration itself leaves it
   stopped.

Interrupted migration records a hash-checked journal. Repeating it resumes only
matching transaction-owned data; changed destination content is preserved for
inspection. `migration-status` reports incomplete migration, awaiting enable,
existing destination, or absent legacy state.

## Data and uninstall

Persistent identity, configuration, and logs are separate from manager files.
Checked runtime generations live under `releases/`; `current` selects the active
generation and `previous` records the prior one. Successful module activation,
engine preparation or application, and boot remove unreferenced completed
versions. Cleanup retains both release pointers, engines selected by
`engine-current` and `engine-ready`, and versions still in use by module
commands or processes. A pending engine transaction defers cleanup until recovery
completes. Cleanup failures are reported without failing an otherwise successful
operation and are retried at the next opportunity. Temporary staging directories
are outside this cleanup policy.

The first upgrade from a runtime without version leases defers pruning until
the next boot. This protects commands still running the older runtime; cleanup
resumes after reboot without changing service enablement or login state.

Uninstall stops owned processes but preserves this module's data. To discard a login,
uninstall or stop the module first, then manually remove
`/data/adb/tailscale-ksu`. Previous modules' data belongs to those modules and
is never purged by Tailscale for KSU.

## Module updates

KernelSU Manager uses the catalog-hosted update feed for `tailscale-ksu`. It
becomes available after the module is listed with a valid stable release.
Before listing, obtain packages from this project's GitHub releases.
