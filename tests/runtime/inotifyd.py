#!/usr/bin/env python3
"""Host inotifyd adapter: real blocking Linux events, BusyBox callback interface."""
import ctypes
import os
import struct
import subprocess
import sys

libc = ctypes.CDLL(None, use_errno=True)
# Match BusyBox's in-place split of FILE:MASK, which is visible in /proc/argv.
# Python cannot safely edit its original argv storage. Re-exec with separate
# path/mask arguments; the implementation accepts both representations below.
if any(":" in spec for spec in sys.argv[2:]):
    expanded = [part for spec in sys.argv[2:] for part in spec.rsplit(":", 1)]
    os.execv(sys.executable, [sys.executable, sys.argv[0], sys.argv[1], *expanded])
fd = libc.inotify_init1(0)
if fd < 0:
    raise OSError(ctypes.get_errno(), "inotify_init1")
masks = {"n": 0x100, "d": 0x200, "m": 0x40, "y": 0x80}
watches = {}
for path, events in zip(sys.argv[2::2], sys.argv[3::2]):
    wd = libc.inotify_add_watch(fd, os.fsencode(path), sum(masks[e] for e in events))
    if wd < 0:
        raise OSError(ctypes.get_errno(), path)
    watches[wd] = path
while True:
    data = os.read(fd, 65536)
    offset = 0
    while offset < len(data):
        wd, mask, cookie, length = struct.unpack_from("iIII", data, offset)
        name = os.fsdecode(data[offset + 16:offset + 16 + length].split(b"\0", 1)[0])
        offset += 16 + length
        events = "".join(letter for letter, bit in masks.items() if mask & bit)
        if wd in watches and events:
            subprocess.run([sys.argv[1], events, watches[wd], name], check=False)
