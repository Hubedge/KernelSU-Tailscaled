#!/system/bin/sh
MODDIR=${0%/*}
sh "$MODDIR/control.sh" stop
sh "$MODDIR/control.sh" inotify-stop
hook="${KST_SERVICE_DIR:-/data/adb/service.d}/tailscale-ksu.sh"
if [ -f "$hook" ] && [ ! -L "$hook" ] &&
  grep -qx '# Tailscale for KSU owned general boot script.' "$hook"; then
  rm -f "$hook"
fi
# Identity and generations are retained for an explicit reinstall or manual purge.
