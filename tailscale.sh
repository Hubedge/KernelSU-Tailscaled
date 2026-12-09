#!/system/bin/sh

cli_error() { printf '%s\n' "KernelSU-Tailscaled: $1" >&2; exit 1; }

# Both spellings are accepted by Go's flag parser. Keep this entrypoint scoped
# to the module even when the caller supplies flags after the subcommand.
for argument in "$@"; do
  case "$argument" in
    --socket|-socket|--socket=*|-socket=*)
      printf '%s\n' 'KernelSU-Tailscaled: socket overrides are not supported by this launcher' >&2
      exit 2
      ;;
  esac
done

MODDIR=$(cd "${0%/*}" && pwd -P) || exit 1
TS_DIR=${TS_DIR:-/data/adb/kernelsu-tailscaled}
case "$TS_DIR" in /*) ;; *) cli_error invalid-state-root ;; esac
[ ! -L "$TS_DIR" ] && [ ! -L "$TS_DIR/releases" ] || cli_error symlink-state-root
[ -L "$TS_DIR/current" ] || cli_error 'No active runtime; install or explicitly start the module first'
BUNDLE_DIR=$(readlink -f "$TS_DIR/current") || cli_error invalid-current-pointer
releases=$(cd "$TS_DIR/releases" && pwd -P) || exit 1
[ "${BUNDLE_DIR%/*}" = "$releases" ] && [ -d "$BUNDLE_DIR" ] || cli_error invalid-current-target
SCRIPT_DIR="$BUNDLE_DIR/tailscale/scripts"
export MODDIR TS_DIR BUNDLE_DIR

# current refers to an activated, verified bundle. Shared startup selects the
# engine and takes directory leases; it does not start or enable the runtime.
. "$SCRIPT_DIR/common.sh"
# Explicit inheritance is required by Android mksh. Exec preserves terminal I/O,
# signals, and the upstream exit code without holding the lifecycle lock.
exec "$TAILSCALE_BIN" --socket="$SOCKET_FILE" "$@" 6>&6 5>&5
