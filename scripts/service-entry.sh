#!/system/bin/sh
# KernelSU-Tailscaled owned general boot script.
MODDIR=${MODDIR:-/data/adb/modules/kernelsu-tailscaled}
while [ "$(getprop sys.boot_completed)" != 1 ]; do sleep 1; done
[ -f "$MODDIR/control.sh" ] || exit 0
sh "$MODDIR/control.sh" inotify-start || exit 1
sh "$MODDIR/control.sh" boot
