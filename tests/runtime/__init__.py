import shlex
import shutil
from pathlib import Path


def busybox_for_runtime(path: Path) -> str:
    """Use real BusyBox applets with host locking and the runtime's nc fixture."""
    busybox = shutil.which('busybox')
    if busybox is None:
        raise FileNotFoundError('BusyBox required')
    # Ubuntu builds omit flock and nc's -z option. PATH supplies host flock
    # and the same fake nc used by the lifecycle tests without BusyBox.
    path.write_text('#!/bin/sh\n'
                    'case "$1" in flock|nc|inotifyd) exec "$@" ;; esac\n'
                    f'exec {shlex.quote(busybox)} "$@"\n')
    path.chmod(0o755)
    return str(path)
