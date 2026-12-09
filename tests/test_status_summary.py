import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != 'posix', reason='POSIX shell required')
class TestStatusSummary:
    @pytest.fixture(
        autouse=True,
        params=[
            pytest.param(['sh'], id="host"),
            pytest.param([shutil.which('mksh') or 'mksh'], id="mksh",
                         marks=pytest.mark.skipif(not shutil.which('mksh'), reason="Android mksh compatibility required")),
            pytest.param([shutil.which('busybox') or 'busybox', 'sh'], id="busybox",
                         marks=pytest.mark.skipif(not shutil.which('busybox'), reason="BusyBox ash compatibility required")),
        ],
    )
    def setup_summary(self, tmp_path, request):
        self.shell = request.param
        self.root = tmp_path
        self.mod = self.root / 'module'
        self.state = self.root / 'state'
        self.bundle = self.root / 'bundle'
        self.commands = self.root / 'commands'
        for path in [self.mod, self.state / 'run', self.bundle / 'bin', self.commands]:
            path.mkdir(parents=True)
        parser = self.bundle / 'tailscale/scripts'
        parser.mkdir(parents=True)
        shutil.copy(ROOT / 'tailscale/scripts/json.awk', parser / 'json.awk')
        self.prop = self.mod / 'module.prop'
        self.prop.write_text('id=kernelsu-tailscaled\nversion=test\ndescription=old\ncustom=keep\n')
        (self.bundle / 'engine-version').write_text('1.104.2\n')
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\ncat "$TS_DIR/status.json"\n')
        (self.bundle / 'bin/tailscale').chmod(0o755)
        self.write_status()
        (self.state / 'run/lifecycle').write_text('running\n')
        # Change the clock without waiting a minute to test duplicate suppression.
        (self.commands / 'date').write_text('#!/bin/sh\ncat "$TS_DIR/clock"\n')
        (self.commands / 'date').chmod(0o755)
        (self.state / 'clock').write_text('12:00\n')
        self.env = dict(os.environ, MODDIR=str(self.mod), TS_DIR=str(self.state),
                        BUNDLE_DIR=str(self.bundle), KST_STAGED_DIR=str(self.root / 'staged'),
                        KST_CLI_TIMEOUT='1', KST_BUSYBOX=str(self.root / 'absent-busybox'),
                        PATH=str(self.commands) + ':' + os.environ['PATH'])

    def summary(self):
        result = subprocess.run([*self.shell, str(ROOT / 'scripts/status-summary.sh')],
                                env=self.env, capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
        return self.prop.read_text()

    def write_status(self, backend='Running', ips=None):
        (self.state / 'status.json').write_text(json.dumps({
            'BackendState': backend,
            'TailscaleIPs': ['100.100.1.1'] if ips is None else ips,
        }))

    def test_unchanged_status_keeps_file_and_last_change_timestamp(self):
        first = self.summary()
        stat = self.prop.stat()
        (self.state / 'clock').write_text('12:30\n')
        assert first == self.summary()
        assert stat.st_ino == self.prop.stat().st_ino
        assert stat.st_mtime_ns == self.prop.stat().st_mtime_ns
        assert list(self.mod.glob('*.tmp.*')) == []
        assert '[12:00 | service is running]' in first
        assert 'custom=keep\n' in first

    def test_lifecycle_ip_and_update_changes_refresh_description(self):
        self.summary()
        (self.state / 'clock').write_text('12:30\n')
        (self.state / 'run/lifecycle').write_text('failed\n')
        assert '[12:30 | service failed]' in self.summary()
        self.write_status(ips=['100.100.1.2'])
        assert '100.100.1.2' in self.summary()
        staged = Path(self.env['KST_STAGED_DIR'])
        staged.mkdir()
        (staged / 'module.prop').write_text('version=next\n')
        assert 'update pending reboot: next' in self.summary()
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(self.state / 'run/tailscaled.sock'))
            assert 'UI ready' in self.summary()

    def test_hung_cli_is_bounded_and_falls_back(self):
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\nexec sleep 30\n')
        start = time.monotonic()
        assert 'status unavailable' in self.summary()
        assert time.monotonic() - start < 3

    @pytest.mark.skipif(not shutil.which('busybox'), reason='BusyBox timeout required')
    def test_busybox_timeout_bounds_summary(self):
        self.env['KST_BUSYBOX'] = shutil.which('busybox')
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\nexec sleep 30\n')
        start = time.monotonic()
        assert 'status unavailable' in self.summary()
        assert time.monotonic() - start < 3

    def test_failed_cli_does_not_publish_its_stdout_as_an_ip(self):
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\ncat "$TS_DIR/status.json"\nexit 1\n')
        assert 'status unavailable' in self.summary()

    @pytest.mark.parametrize(('backend', 'ips', 'expected'), [
        ('NeedsLogin', ['100.100.1.1'], 'login required'),
        ('NeedsMachineAuth', [], 'device approval required'),
        ('Stopped', ['100.100.1.1'], 'Tailscale stopped'),
        ('Starting', [], 'Tailscale starting'),
        ('NoState', [], 'Tailscale starting'),
        ('Running', [], 'no IPv4 address'),
        ('Running', ['fd7a:115c:a1e0::1'], 'no IPv4 address'),
        ('Running', ['fd7a:115c:a1e0::1', '100.85.150.112'], '100.85.150.112'),
        ('UnknownFutureState', [], 'Tailscale state unknown'),
        ('Running', ['999.1.2.3'], 'status unavailable'),
    ])
    def test_backend_and_address_conditions(self, backend, ips, expected):
        self.write_status(backend, ips)
        assert f' | {expected} | ' in self.summary()

    def test_malformed_status_is_inconclusive(self):
        (self.state / 'status.json').write_text('{"BackendState":"Running"')
        assert 'status unavailable' in self.summary()

    def test_unavailable_engine_replaces_stale_description(self):
        scripts = self.bundle / 'tailscale/scripts'
        shutil.copy(ROOT / 'tailscale/scripts/engine-lib.sh', scripts / 'engine-lib.sh')
        (self.state / 'engine-current').symlink_to(self.root / 'missing-engine')
        assert 'engine unavailable' in self.summary()

    def test_stopped_module_does_not_query_cli(self):
        (self.state / 'run/lifecycle').write_text('stopped\n')
        (self.bundle / 'bin/tailscale').write_text('#!/bin/sh\nexec sleep 30\n')
        start = time.monotonic()
        assert 'Tailscale stopped' in self.summary()
        assert time.monotonic() - start < 1
