#!/system/bin/sh

kst_error() { printf '%s\n' "KernelSU-Tailscaled: $1" >&2; }

kst_awk() {
  if [ -x "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" ]; then
    "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" awk "$@"
  else command awk "$@"; fi
}

kst_private_root() {
  case "$TS_DIR" in /*) ;; *) kst_error invalid-state-root; return 1 ;; esac
  [ ! -L "$TS_DIR" ] || { kst_error symlink-state-root; return 1; }
  umask 077
  mkdir -p "$TS_DIR" || return 1
  for entry in run releases config logs; do
    [ ! -L "$TS_DIR/$entry" ] || { kst_error symlink-state-directory; return 1; }
    mkdir -p "$TS_DIR/$entry" || return 1
    chmod 0700 "$TS_DIR/$entry" || return 1
  done
  chmod 0700 "$TS_DIR"
}

kst_prop() { sed -n "s/^$2=//p" "$1/module.prop"; }

kst_verify_bundle() (
  root=$1
  [ -d "$root" ] && [ ! -L "$root" ] && [ -f "$root/bundle.sha256" ] || exit 1
  [ -z "$(find "$root" -type l -print)" ] || { kst_error symlink-bundle; exit 1; }
  kst_awk '
    length($1) != 64 || $1 ~ /[^0-9a-f]/ || NF != 2 { exit 1 }
    $0 != $1 "  " $2 { exit 1 }
    $2 !~ /^[A-Za-z0-9_-][A-Za-z0-9_.\/-]*$/ || $2 ~ /(^|\/)\.\.?($|\/)|\/\/|\/$/ { exit 1 }
    $2 == "bundle.sha256" || $2 == "disable" || $2 == "remove" || $2 == "update" { exit 1 }
    seen[$2]++ { exit 1 }
    END { if (NR == 0) exit 1 }
  ' "$root/bundle.sha256" || { kst_error invalid-bundle-manifest; exit 1; }
  for required in module.prop engine-version control.sh bin/tailscale bin/tailscaled \
    scripts/bundle-lib.sh scripts/runtime-control.sh scripts/activate-runtime.sh scripts/migrate-legacy.sh \
    scripts/status-summary.sh scripts/hot-finalize.sh \
    tailscale/scripts/common.sh tailscale/scripts/tailscale-service; do
    grep -q "  $required\$" "$root/bundle.sha256" || { kst_error incomplete-bundle; exit 1; }
  done
  [ "$(kst_prop "$root" id)" = kernelsu-tailscaled ] || { kst_error wrong-module-id; exit 1; }
  code=$(kst_prop "$root" versionCode)
  case "$code" in ''|*[!0-9]*|0*) kst_error invalid-version-code; exit 1 ;; esac
  [ "${#code}" -le 10 ] && [ "$code" -le 2147483647 ] || exit 1
  (cd "$root" && sha256sum -c bundle.sha256 >/dev/null 2>&1) || { kst_error bundle-hash-mismatch; exit 1; }
  find "$root" -type f | while IFS= read -r file; do
    relative=${file#"$root/"}
    case "$relative" in bundle.sha256|customize.sh|disable|remove|update) continue ;; esac
    grep -Fqx "$(sha256sum "$file" | cut -d ' ' -f 1)  $relative" "$root/bundle.sha256" || exit 1
  done || { kst_error undeclared-bundle-file; exit 1; }
)

kst_current() (
  [ -e "$TS_DIR/current" ] || [ -L "$TS_DIR/current" ] || exit 0
  [ -L "$TS_DIR/current" ] || { kst_error invalid-current-pointer; exit 1; }
  resolved=$(readlink -f "$TS_DIR/current") || exit 1
  releases=$(cd "$TS_DIR/releases" && pwd -P) || exit 1
  if [ "${resolved%/*}" != "$releases" ] || [ ! -d "$resolved" ]; then
    kst_error invalid-current-target
    exit 1
  fi
  printf '%s\n' "$resolved"
)

kst_generation() (
  source=$1
  kst_verify_bundle "$source" || exit 1
  digest=$(sha256sum "$source/bundle.sha256" | cut -d ' ' -f 1)
  target="$TS_DIR/releases/$(kst_prop "$source" versionCode)-$digest"
  if [ -e "$target" ]; then
    kst_verify_bundle "$target" || exit 1
    printf '%s\n' "$target"
    exit 0
  fi
  temporary=$(mktemp -d "$TS_DIR/releases/.prepare.XXXXXX") || exit 1
  trap 'rm -rf "$temporary"' EXIT HUP INT TERM
  while read -r digest relative; do
    case "$relative" in */*) mkdir -p "$temporary/${relative%/*}" || exit 1 ;; esac
    cp "$source/$relative" "$temporary/$relative" || exit 1
  done < "$source/bundle.sha256"
  cp "$source/bundle.sha256" "$temporary/bundle.sha256" || exit 1
  find "$temporary" -type d -exec chmod 0700 {} \; || exit 1
  find "$temporary" -type f -exec chmod 0600 {} \; || exit 1
  find "$temporary/bin" "$temporary/tailscale/scripts" "$temporary/scripts" -type f -exec chmod 0700 {} \; || exit 1
  kst_verify_bundle "$temporary" || exit 1
  mv "$temporary" "$target" || exit 1
  trap - EXIT HUP INT TERM
  printf '%s\n' "$target"
)

kst_pointer() {
  ln -s "$2" "$TS_DIR/.$1.$$" || return 1
  if [ -x "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" ]; then
    "${KST_BUSYBOX:-/data/adb/ksu/bin/busybox}" mv -fT "$TS_DIR/.$1.$$" "$TS_DIR/$1"
  else
    mv -fT "$TS_DIR/.$1.$$" "$TS_DIR/$1"
  fi
}

kst_runtime() { BUNDLE_DIR="$1" sh "$1/tailscale/scripts/tailscale-service" "$2" 9>&9; }

# Pre-lease controllers can keep unlocked readers and unexported engine
# selections alive. One reboot retires all such readers without guessing from
# process names or treating an inconclusive process inspection as proof of exit.
# Return 0 when ready, 1 for adoption deferral, 2 for invalid metadata or I/O.
kst_cleanup_adoption() (
  marker="$TS_DIR/run/version-cleanup-adoption-boot"
  if [ ! -e "$marker" ] && [ ! -L "$marker" ]; then
    legacy=0
    for release in "$TS_DIR/releases/"*; do
      [ -d "$release" ] && [ ! -L "$release" ] || continue
      printf '%s\n' "${release##*/}" | grep -Eq '^[1-9][0-9]*-[0-9a-f]{64}$' || continue
      grep -Fqx 'runtime_leases() {' "$release/tailscale/scripts/common.sh" 2>/dev/null && continue
      legacy=1
      break
    done
    [ "$legacy" = 1 ] || exit 0
  fi
  boot=$(cat /proc/sys/kernel/random/boot_id) || exit 2
  printf '%s\n' "$boot" | grep -Eq '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' || exit 2
  if [ -e "$marker" ] || [ -L "$marker" ]; then
    [ -f "$marker" ] && [ ! -L "$marker" ] || exit 2
    adopted=$(cat "$marker") || exit 2
    printf '%s\n' "$adopted" | grep -Eq '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' || exit 2
    [ "$boot" != "$adopted" ]
    exit $?
  fi
  temporary=$(mktemp "$TS_DIR/run/.cleanup-adoption.XXXXXX") || exit 2
  trap 'rm -f "$temporary"' EXIT HUP INT TERM
  printf '%s\n' "$boot" > "$temporary" && mv "$temporary" "$marker" || exit 2
  exit 1
)

# Called only under the control lock. Validate all roots and pointers before
# deleting anything; a pending rollback owns versions outside these pointers.
kst_prune_versions() (
  [ ! -e "$TS_DIR/engine-transaction" ] && [ ! -L "$TS_DIR/engine-transaction" ] || exit 0
  [ ! -L "$TS_DIR" ] || exit 1
  state=$(cd "$TS_DIR" && pwd -P) || exit 1
  for root in releases engines; do
    [ ! -L "$state/$root" ] || exit 1
    if [ -e "$state/$root" ]; then [ -d "$state/$root" ] || exit 1; fi
  done
  current='' previous='' engine_current='' engine_ready=''
  for pointer in current previous engine-current engine-ready; do
    path="$state/$pointer"
    [ -e "$path" ] || [ -L "$path" ] || continue
    [ -L "$path" ] || exit 1
    target=$(readlink -f "$path") || exit 1
    case "$pointer" in current|previous) root=releases ;; *) root=engines ;; esac
    [ "${target%/*}" = "$state/$root" ] && [ -d "$target" ] && [ ! -L "$target" ] || exit 1
    case "$pointer" in
      current) current=$target ;;
      previous) previous=$target ;;
      engine-current) engine_current=$target ;;
      engine-ready) engine_ready=$target ;;
    esac
  done
  caller=$(cd "$BUNDLE_DIR" && pwd -P) || exit 1
  kst_cleanup_adoption
  case "$?" in 0) ;; 1) exit 0 ;; *) exit 1 ;; esac
  result=0
  for root in releases engines; do
    for path in "$state/$root/"*; do
      [ -d "$path" ] && [ ! -L "$path" ] || continue
      case "$path" in "$current"|"$previous"|"$engine_current"|"$engine_ready"|"$caller") continue ;; esac
      # Only completed version names generated by kst_generation/engine_prepare.
      name=${path##*/}
      if [ "$root" = releases ]; then
        printf '%s\n' "$name" | grep -Eq '^[1-9][0-9]*-[0-9a-f]{64}$' || continue
      else
        printf '%s\n' "$name" | grep -Eq '^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}-(arm|arm64)-[0-9a-f]{64}$' || continue
      fi
      # Nonblocking exclusive leases defer active controllers, process parents,
      # executables and log readers. The directory is also the retryable lock.
      (
        exec 4<"$path" || exit 1
        flock_command -xn 4 || exit 0
        rm -rf "$path" 4>&4 9>&9
      ) || result=1
    done
  done
  exit "$result"
)

kst_cleanup_versions() {
  kst_prune_versions || kst_error 'Version cleanup failed; will retry at the next cleanup opportunity'
  return 0
}

kst_require_identity_choice() {
  [ ! -e "$TS_DIR/migration.pending" ] || { kst_error migration-incomplete; return 1; }
  if [ ! -e "$TS_DIR/tailscaled.state" ] && \
    { [ -e "$KST_LEGACY_DIR/tailscaled.state" ] || [ -e "$KST_LEGACY_DIR/tmp/tailscaled.state" ]; }; then
    kst_error migration-required
    return 1
  fi
}
