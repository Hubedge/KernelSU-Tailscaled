import os
import shutil
import signal
import socket
import time

import pytest

from tests.runtime.harness import ROOT
from tests.runtime import busybox_for_runtime


@pytest.mark.skipif(os.name != 'posix', reason='Linux runtime events required')
class TestSummaryEvents:
    @pytest.fixture(autouse=True, params=['sh', 'mksh', 'busybox'])
    def setup_summary(self, runtime, request):
        self.runtime = runtime
        shell = shutil.which(request.param)
        if not shell:
            pytest.skip('Requested shell unavailable')
        if request.param == 'busybox':
            # Android uses mksh plus BusyBox applets; exercise that combination.
            runtime.env['KST_BUSYBOX'] = busybox_for_runtime(runtime.root / 'busybox')
            runtime.env['KST_SHELL'] = shutil.which('mksh') or '/bin/sh'
        else:
            runtime.env['KST_SHELL'] = shell
        scripts = runtime.bundle / 'scripts'
        scripts.mkdir()
        shutil.copy(ROOT / 'scripts/status-summary.sh', scripts / 'status-summary.sh')
        (runtime.bundle / 'engine-version').write_text('1.106.4\n')
        (runtime.root / 'trace-queries').touch()
        self.prop = runtime.mod / 'module.prop'

    def eventually(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            time.sleep(0.05)
        pytest.fail('Summary event did not complete')

    def send(self, event):
        import json

        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(json.dumps(event).encode(), str(self.runtime.root / 'notify.sock'))

    def pid(self, name):
        return int((self.runtime.state / 'run' / f'{name}.pid').read_text().splitlines()[0])

    def test_login_address_and_logout_refresh_without_lifecycle_action(self):
        runtime = self.runtime
        runtime.write_status(backend='NeedsLogin', TailscaleIPs=[])
        runtime.start()
        self.eventually(lambda: 'login required' in self.prop.read_text())
        daemon = self.pid('tailscaled')
        runtime.write_status()
        self.send({'LoginFinished': {}})
        self.eventually(lambda: ' | 100.100.1.1 | ' in self.prop.read_text())
        runtime.write_status(TailscaleIPs=['100.100.1.7'])
        self.send({'SelfChange': {'Addresses': ['100.100.1.7/32']}})
        self.eventually(lambda: ' | 100.100.1.7 | ' in self.prop.read_text())
        runtime.write_status(backend='NeedsLogin', TailscaleIPs=[])
        self.send({'State': 3})
        self.eventually(lambda: 'login required' in self.prop.read_text())
        assert self.pid('tailscaled') == daemon
        assert not (runtime.state / 'logs/notify.log').exists()

    def test_idle_and_irrelevant_events_do_not_probe_or_rewrite(self):
        runtime = self.runtime
        runtime.start()
        self.eventually(lambda: ' | 100.100.1.1 | ' in self.prop.read_text())
        before = self.prop.stat()
        calls = (runtime.root / 'status-calls').read_text()
        self.send({'State': None, 'Prefs': {'PrivateNodeKey': 'PRIVATE_SENTINEL'}})
        self.send({'Health': {'Warnings': []}})
        time.sleep(1.2)
        assert (runtime.root / 'status-calls').read_text() == calls
        assert self.prop.stat().st_ino == before.st_ino
        assert self.prop.stat().st_mtime_ns == before.st_mtime_ns
        # A relevant event with unchanged state may probe, but must not write.
        self.send({'SelfChange': {'Name': 'renamed.example.ts.net.'}})
        self.eventually(lambda: (runtime.root / 'status-calls').read_text() != calls)
        time.sleep(0.2)
        assert self.prop.stat().st_ino == before.st_ino
        assert self.prop.stat().st_mtime_ns == before.st_mtime_ns

    def test_stop_revokes_subscriber_and_queued_refresh(self):
        runtime = self.runtime
        runtime.start()
        self.eventually(lambda: ' | 100.100.1.1 | ' in self.prop.read_text())
        assert runtime.run_command('stop').returncode == 0
        # Exercise a callback that was queued before Stop acquired the lock.
        result = runtime.common('"$KST_SHELL" "$NOTIFY_SCRIPT" refresh')
        assert result.returncode == 0, result.stderr
        for name in ['notify', 'notify-parent', 'notify-log']:
            assert not (runtime.state / 'run' / f'{name}.pid').exists()
        calls = (runtime.root / 'status-calls').read_text()
        time.sleep(1.2)
        assert (runtime.root / 'status-calls').read_text() == calls

    def test_event_waits_through_controller_contention(self):
        import fcntl

        runtime = self.runtime
        runtime.env['KST_LOCK_TIMEOUT'] = '1'
        runtime.start()
        self.eventually(lambda: ' | 100.100.1.1 | ' in self.prop.read_text())
        with (runtime.state / 'run/control.lock').open('r') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            runtime.write_status(TailscaleIPs=['100.100.1.6'])
            self.send({'SelfChange': {}})
            time.sleep(1.3)
            assert ' | 100.100.1.1 | ' in self.prop.read_text()
        self.eventually(lambda: ' | 100.100.1.6 | ' in self.prop.read_text())

    def test_subscriber_and_daemon_recovery_restore_updates(self):
        runtime = self.runtime
        runtime.start()
        self.eventually(lambda: ' | 100.100.1.1 | ' in self.prop.read_text())
        original = self.pid('notify')
        os.kill(original, signal.SIGKILL)
        self.eventually(lambda: self.pid('notify') != original)
        runtime.write_status(TailscaleIPs=['100.100.1.8'])
        self.eventually(lambda: self.send({'SelfChange': {}}) is None)
        self.eventually(lambda: ' | 100.100.1.8 | ' in self.prop.read_text())
        daemon = self.pid('tailscaled')
        os.kill(daemon, signal.SIGKILL)
        self.eventually(lambda: self.pid('tailscaled') != daemon)
        runtime.write_status(TailscaleIPs=['100.100.1.9'])
        self.eventually(lambda: self.send({'SelfChange': {}}) is None)
        self.eventually(lambda: ' | 100.100.1.9 | ' in self.prop.read_text())
