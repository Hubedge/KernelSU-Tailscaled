import concurrent.futures
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.runtime import busybox_for_runtime


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix' and Path('/proc').exists(), 'Linux behavior tests; run in WSL')
class RuntimeBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kst-runtime-')
        self.root = Path(self.temp.name)
        self.bundle = self.root / 'bundle'
        self.state = self.root / 'state'
        self.mod = self.root / 'module'
        self.bin = self.bundle / 'bin'
        self.mod.mkdir()
        self.bin.mkdir(parents=True)
        shutil.copytree(ROOT / 'tailscale', self.bundle / 'tailscale')
        for file in (self.bundle / 'tailscale/scripts').iterdir():
            if file.is_file():
                file.write_bytes(file.read_bytes().replace(b'#!/system/bin/sh', b'#!/bin/sh'))
                file.chmod(0o755)
        (self.bundle / 'module.prop').write_text('version=2.0.0-beta.1\nversionCode=20000001\n')
        (self.mod / 'module.prop').write_text('version=2.0.0-beta.1\n')
        for name in ['tailscale', 'tailscaled', 'ip', 'nc', 'settings', 'getprop']:
            shutil.copy(ROOT / 'tests/runtime/fake_runtime.py', self.bin / name)
            (self.bin / name).chmod(0o755)
        shutil.copy(ROOT / 'tests/runtime/inotifyd.py', self.bin / 'inotifyd')
        if os.environ.get('KST_TEST_INOTIFY_BUSYBOX'):
            import shlex
            (self.bin / 'inotifyd').write_text(
                '#!/bin/sh\nexec ' + shlex.quote(os.environ['KST_TEST_INOTIFY_BUSYBOX']) + ' inotifyd "$@"\n')
        (self.bin / 'inotifyd').chmod(0o755)
        (self.state / 'config').mkdir(parents=True)
        (self.state / 'run').mkdir()
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        # Existing lifecycle regressions exercise supervision of an opted-in
        # panel. Dedicated tests below exercise the new on-demand defaults.
        self.config = (ROOT / 'tailscale/config/module.conf').read_text().replace('127.0.0.1:8088', f'127.0.0.1:{self.port}').replace('WEB_AUTOSTART=false', 'WEB_AUTOSTART=true').replace('SUPERVISOR_INTERVAL=30', 'SUPERVISOR_INTERVAL=1').replace('RESTART_BACKOFF_MAX=60', 'RESTART_BACKOFF_MAX=4')
        self.set_config(self.config)
        self.write_status()
        (self.root / 'prefs.json').write_text(json.dumps({'Hostname': '', 'CorpDNS': False, 'RouteAll': False, 'Persist': {'PrivateNodeKey': 'PRIVATE_SENTINEL'}}))
        (self.root / 'link').touch()
        (self.root / 'addresses').write_text('7: tailscale0 inet 100.100.1.1/32 scope global tailscale0\n')
        (self.root / 'routes').write_text('100.100.1.2 dev tailscale0 table 52 src 100.100.1.1\n')
        self.env = dict(os.environ, BUNDLE_DIR=str(self.bundle), TS_DIR=str(self.state), MODDIR=str(self.mod), FIXTURE_ROOT=str(self.root), PATH=str(self.bin) + ':' + os.environ['PATH'], KST_SHELL='/bin/sh', KST_CLI_TIMEOUT='1', KST_START_TIMEOUT='3', KST_STOP_TIMEOUT='1', KST_LOCK_TIMEOUT='2', KST_STAGED_DIR=str(self.root / 'staged'))
        self.scripts = self.bundle / 'tailscale/scripts'
        self.service = self.scripts / 'tailscale-service'
        # Use the same controller path that inotifyd invokes on Android.
        (self.mod / 'control.sh').write_text('#!/bin/sh\nexec "$KST_SHELL" "$BUNDLE_DIR/tailscale/scripts/tailscale-service" "$@"\n')

    def tearDown(self):
        self.run_command('stop', timeout=15)
        for proc in Path('/proc').iterdir():
            if proc.name.isdigit() and int(proc.name) != os.getpid():
                try:
                    if str(self.root).encode() in (proc / 'cmdline').read_bytes():
                        os.kill(int(proc.name), signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass
        self.temp.cleanup()

    def set_config(self, text):
        (self.state / 'config/module.conf').write_text(text)

    def write_status(self, backend='Running', peers=True, **extra):
        status = {'BackendState': backend, 'TailscaleIPs': ['100.100.1.1'], 'Self': {'DNSName': 'fixture.example.ts.net.'}, 'Peer': {'peer': {'TailscaleIPs': ['100.100.1.2']}} if peers else {}, 'Health': []}
        status.update(extra)
        (self.root / 'status.json').write_text(json.dumps(status))

    def run_command(self, command, timeout=15, env=None):
        return subprocess.run(['/bin/sh', str(self.service), command], env=env or self.env, capture_output=True, text=True, timeout=timeout)

    def status(self):
        result = self.run_command('status-json')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def start(self):
        result = self.run_command('start')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def common(self, body):
        return subprocess.run(['/bin/sh', '-c', '. "$BUNDLE_DIR/tailscale/scripts/common.sh"; ' + body], env=self.env, capture_output=True, text=True, timeout=10)

    def test_native_health_rejects_missing_interface(self):
        (self.root / 'link').unlink()
        result = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-tunnel'), 'health'], env=self.env)
        self.assertNotEqual(result.returncode, 0)

    @unittest.skipUnless(shutil.which('busybox'), 'Install BusyBox for the actual AWK parser regression')
    def test_busybox_json_parser_handles_scalars_and_arrays(self):
        payload = {'BackendState': 'Running', 'flag': True, 'empty': None,
                   'number': 123, 'fraction': 1.25, 'list': [False, None, 4]}
        result = subprocess.run([shutil.which('busybox'), 'awk', '-v', 'action=backend',
                                 '-f', str(self.scripts / 'json.awk')],
                                input=json.dumps(payload), text=True, capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('Running', result.stdout.strip())

    @unittest.skipUnless(shutil.which('mksh'), 'Install mksh for Android descriptor inheritance regression')
    def test_android_mksh_inherits_control_and_inotify_locks(self):
        env = dict(self.env, KST_SHELL=shutil.which('mksh'))
        try:
            result = subprocess.run([env['KST_SHELL'], str(self.service), 'start'],
                                    env=env, capture_output=True, text=True, timeout=15)
        except subprocess.TimeoutExpired as error:
            self.fail((error.stdout or b'').decode() + (error.stderr or b'').decode())
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn('Bad file descriptor', result.stderr)
        time.sleep(0.5)
        self.assertEqual('running', self.status()['components']['inotifyd'])
        stopped = subprocess.run([env['KST_SHELL'], str(self.service), 'stop'],
                                 env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)

    def test_config_is_data_not_shell(self):
        sentinel = self.root / 'INJECTED'
        self.set_config(self.config + f'UNKNOWN=$(touch {sentinel})\n')
        result = self.run_command('start')
        self.assertFalse(sentinel.exists())
        self.assertNotEqual(result.returncode, 0)

    def test_stop_and_disable_work_with_invalid_configuration(self):
        self.start()
        self.set_config('MODE=invalid\n')
        stopped = self.run_command('stop')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(self.run_command('disable').returncode, 0)
        self.assertTrue((self.mod / 'disable').exists())
        status = self.status()
        self.assertEqual(status['schemaVersion'], 2)
        self.assertEqual(status['lifecycle'], 'disabled')
        self.assertEqual(status['components']['daemon'], 'stopped')

    def test_config_cache_invalidates_after_failed_reload(self):
        # A failed reload must not let a restored file reuse partially parsed values.
        original = self.config
        (self.root / 'original.conf').write_text(original)
        result = self.common('''
          load_config || exit 1
          is_android_runtime() { echo probe >> "$FIXTURE_ROOT/probes"; return 1; }
          load_config || exit 2
          [ ! -e "$FIXTURE_ROOT/probes" ] || exit 3
          printf 'MODE=userspace\nUNKNOWN=bad\n' > "$CONFIG_DIR/module.conf"
          load_config && exit 4
          cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
          load_config || exit 5
          [ "$MODE" = native ] && [ -e "$FIXTURE_ROOT/probes" ]
        ''')
        self.assertEqual(0, result.returncode, result.stderr)

    def test_failed_config_reload_preserves_values_and_omitted_defaults(self):
        original = self.config.replace('MODE=native\n', '').replace('CONTROL_PROXY=\n', '')
        (self.root / 'original.conf').write_text(original)
        for shell in ['/bin/sh', shutil.which('mksh'), shutil.which('busybox')]:
            if not shell:
                continue
            with self.subTest(shell=shell):
                self.set_config(original)
                command = [shell, 'ash'] if Path(shell).name == 'busybox' else [shell]
                result = subprocess.run(command + ['-c', '''
                  . "$BUNDLE_DIR/tailscale/scripts/common.sh"
                  is_android_runtime() { return 0; }
                  load_config || exit 1
                  printf 'MODE=userspace\nCONTROL_PROXY=http://127.0.0.1:9999\nUNKNOWN=bad\n' > "$CONFIG_DIR/module.conf"
                  load_config && exit 2
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ] || exit 3
                  [ "$TS_FORCE_LINUX_BIND_TO_DEVICE" = true ] || exit 4
                  cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
                  load_config || exit 5
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ] || exit 6
                  printf 'MODE=userspace\nCONTROL_PROXY=http://127.0.0.1:9999\n' > "$CONFIG_DIR/module.conf"
                  load_config || exit 7
                  [ "$MODE" = userspace ] && [ -z "${TS_FORCE_LINUX_BIND_TO_DEVICE:-}" ] || exit 8
                  cp "$FIXTURE_ROOT/original.conf" "$CONFIG_DIR/module.conf"
                  load_config || exit 9
                  [ "$MODE" = native ] && [ -z "$CONTROL_PROXY" ]
                '''], env=self.env, capture_output=True, text=True, timeout=10)
                self.assertEqual(0, result.returncode, result.stderr)

    def test_cached_liveness_revalidates_changed_records_and_keeps_stop_strict(self):
        self.start()
        result = self.common('''
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" '' || exit 1
          cache=$OWNED_SNAPSHOT
          pid_matches() { return 1; }
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" "$cache" || exit 2
          owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" && exit 3
          # A syntactically valid but changed record must trigger full revalidation.
          sed -i '3s|.*|/different-executable|' "$DAEMON_PID"
          cached_owned_alive "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE" "$cache" && exit 4
          exit 0
        ''')
        self.assertEqual(0, result.returncode, result.stderr)
        # Restore the record so tearDown can stop the fixture without ambiguity.
        pid = int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])
        result = self.common(f'write_pid "$DAEMON_PID" {pid} "$TAILSCALED_BIN" "--socket=$SOCKET_FILE"')
        self.assertEqual(0, result.returncode, result.stderr)

    def test_process_starttime_handles_parentheses_and_rejects_zombies(self):
        import sys
        proc = subprocess.Popen(
            [sys.executable, '-c', 'import ctypes, time; '
             'ctypes.CDLL(None).prctl(15, b"name ) with )"); '
             'print("ready", flush=True); time.sleep(30)'],
            stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual('ready\n', proc.stdout.readline())
            expected = Path(f'/proc/{proc.pid}/stat').read_text().rsplit(') ', 1)[1].split()[19]
            result = self.common(f'process_starttime {proc.pid}')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, result.stdout.strip())
            proc.terminate()
            deadline = time.monotonic() + 3
            while Path(f'/proc/{proc.pid}/stat').read_text().rsplit(') ', 1)[1].split()[0] != 'Z':
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertNotEqual(0, self.common(f'process_starttime {proc.pid}').returncode)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()

    def test_idle_processes_do_not_poll_query_or_write(self):
        scripts = self.bundle / 'scripts'
        scripts.mkdir()
        (scripts / 'status-summary.sh').write_text('#!/bin/sh\necho summary >> "$FIXTURE_ROOT/summaries"\n')
        (scripts / 'hot-finalize.sh').write_text('#!/bin/sh\necho finalize >> "$FIXTURE_ROOT/finalizations"\n')
        self.start()
        # Startup permission/lock setup has completed. Record persistent changes.
        time.sleep(0.3)
        before = {path: path.stat().st_ctime_ns for path in
                  [self.state, self.state / 'run', self.state / 'logs', self.state / 'config',
                   self.state / 'run/control.lock']}
        time.sleep(2.2)
        self.assertFalse((self.root / 'summaries').exists())
        self.assertFalse((self.root / 'finalizations').exists())
        self.assertEqual(before, {path: path.stat().st_ctime_ns for path in before})
        for name in ['tailscaled-parent', 'web-parent']:
            pid = (self.state / 'run' / f'{name}.pid').read_text().splitlines()[0]
            children = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
            executable = (self.state / 'run' / ('tailscaled.pid' if name == 'tailscaled-parent' else 'web.pid')).read_text().splitlines()[0]
            self.assertEqual([executable], children, 'Idle parent must only wait for its executable')

    def test_manager_disable_and_enable_apply_immediately(self):
        self.start()
        (self.mod / 'disable').touch()
        deadline = time.monotonic() + 6
        while self.status()['components']['daemon'] == 'running' and time.monotonic() < deadline:
            time.sleep(0.1)
        status = self.status()
        self.assertEqual('disabled', status['lifecycle'])
        self.assertEqual('running', status['components']['inotifyd'])
        self.assertTrue(all(status['components'][key] == 'stopped' for key in ['daemon', 'web', 'dataPlane']))
        self.assertEqual('disabled', (self.state / 'run/lifecycle').read_text().strip())
        (self.mod / 'disable').unlink()
        deadline = time.monotonic() + 6
        while self.status()['components']['daemon'] != 'running' and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual('running', self.status()['components']['daemon'])

    def test_in_progress_migration_blocks_start_and_is_visible(self):
        (self.state / 'migration.pending').mkdir()
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        self.assertEqual(self.status()['lifecycle'], 'migration-required')
        self.assertNotEqual(self.run_command('start').returncode, 0)
        self.assertFalse((self.root / 'starts').exists())

    def test_migration_origin_prevents_pending_fresh_defaults_rewrite(self):
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        (self.state / 'migration-origin').touch()
        (self.state / 'migration-awaiting-enable').touch()
        (self.state / 'fresh-defaults.pending').touch()
        self.assertIn('migrat', json.dumps(self.status()['diagnostics']).lower())
        self.start()
        self.assertFalse((self.root / 'sets').exists())

    def test_pid_starttime_prevents_reused_pid_termination(self):
        proc = subprocess.Popen(['sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} sleep; sed -i "2s/.*/1/" "{pidfile}"; stop_owned "{pidfile}" sleep')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def test_replaced_executable_keeps_owned_process_and_legacy_records_valid(self):
        directory = self.bin / 'replaceable'
        directory.mkdir()
        executable = directory / 'sleep'
        shutil.copyfile(shutil.which('sleep'), executable)
        executable.chmod(0o755)
        proc = subprocess.Popen([str(executable), '30'])
        try:
            result = self.common(f'write_pid "$RUN_DIR/replaced.pid" {proc.pid} "{executable}" 30')
            self.assertEqual(0, result.returncode, result.stderr)
            record = self.state / 'run/replaced.pid'
            self.assertEqual(6, len(record.read_text().splitlines()))
            replacement = self.bin / 'replacement'
            shutil.copyfile(shutil.which('sleep'), replacement)
            replacement.chmod(0o755)
            replacement.replace(executable)
            self.assertTrue(str(Path(f'/proc/{proc.pid}/exe').readlink()).endswith(' (deleted)'))
            result = self.common(f'owned_alive "$RUN_DIR/replaced.pid" "{executable}" 30')
            self.assertEqual(0, result.returncode, result.stderr)
            # beta.1 wrote five-line records. An upgrade must still stop those.
            record.write_text('\n'.join(record.read_text().splitlines()[:5]) + '\n')
            result = self.common(f'owned_alive "$RUN_DIR/replaced.pid" "{executable}" 30 && '
                                 f'stop_owned "$RUN_DIR/replaced.pid" "{executable}" 30')
            self.assertEqual(0, result.returncode, result.stderr)
            proc.wait(timeout=3)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=3)

    def test_executable_inode_mismatch_retains_live_record(self):
        proc = subprocess.Popen(['sleep', '30'])
        try:
            result = self.common(f'write_pid "$RUN_DIR/inode.pid" {proc.pid} sleep 30')
            self.assertEqual(0, result.returncode, result.stderr)
            record = self.state / 'run/inode.pid'
            lines = record.read_text().splitlines()
            lines[5] = '0:1'
            record.write_text('\n'.join(lines) + '\n')
            result = self.common('owned_alive "$RUN_DIR/inode.pid" sleep 30')
            self.assertNotEqual(0, result.returncode)
            result = self.common('stop_owned "$RUN_DIR/inode.pid" sleep 30')
            self.assertNotEqual(0, result.returncode)
            self.assertIsNone(proc.poll())
            self.assertTrue(record.exists())
        finally:
            proc.terminate()
            proc.wait(timeout=3)

    def test_failed_owned_stop_retains_record_and_returns_failure(self):
        proc = subprocess.Popen(['sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} sleep; kill() {{ return 1; }}; stop_owned "{pidfile}" sleep')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def test_failed_identity_check_retains_live_process_record(self):
        proc = subprocess.Popen(['sleep', '30'])
        try:
            pidfile = self.state / 'run/foreign.pid'
            result = self.common(f'write_pid "{pidfile}" {proc.pid} sleep; '
                                 'pid_matches() { return 1; }; '
                                 f'stop_owned "{pidfile}" sleep')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait()

    def check_hung_argument_reader(self, shell):
        self.start()
        backend = busybox_for_runtime(self.root / 'busybox')
        busybox = self.bin / 'reader-busybox'
        busybox.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = awk ] && [ "$3" = "$BUNDLE_DIR/tailscale/scripts/process-args.awk" ]; then\n'
            '  echo $$ > "$FIXTURE_ROOT/argument-reader.pid"\n'
            '  exec sleep 30\n'
            'fi\n'
            f'exec "{backend}" "$@"\n'
        )
        busybox.chmod(0o755)
        env = dict(self.env, KST_BUSYBOX=str(busybox))
        command = '. "$BUNDLE_DIR/tailscale/scripts/common.sh"; with_control_lock stop_owned "$DAEMON_PID" "$TAILSCALED_BIN" "--socket=$SOCKET_FILE"'
        started = time.monotonic()
        check = subprocess.Popen([shell, '-c', command], env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            record = self.root / 'argument-reader.pid'
            deadline = time.monotonic() + 3
            while not record.exists() and check.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(record.exists())
            reader = int(record.read_text())
            self.assertFalse(Path(f'/proc/{reader}/fd/9').exists())
            stdout, stderr = check.communicate(timeout=4)
            self.assertNotEqual(0, check.returncode, stdout + stderr)
            self.assertLess(time.monotonic() - started, 4)
            # Ambiguous live identity must not be killed or lose its ownership record.
            self.assertTrue((self.state / 'run/tailscaled.pid').exists())
            self.assertEqual('running', self.status()['components']['daemon'])
            self.assertEqual(0, self.common('with_control_lock true').returncode)
        finally:
            if check.poll() is None:
                check.kill()
                check.communicate()

    @unittest.skipUnless(shutil.which('busybox'), 'BusyBox required')
    def test_hung_argument_reader_drops_lock_and_stop_returns_failure(self):
        self.check_hung_argument_reader('/bin/sh')

    @unittest.skipUnless(shutil.which('busybox') and shutil.which('mksh'), 'BusyBox and mksh required')
    def test_mksh_hung_argument_reader_drops_lock_and_stop_returns_failure(self):
        self.check_hung_argument_reader(shutil.which('mksh'))

    def test_stop_does_not_call_path_tr_for_process_arguments(self):
        self.start()
        # A PATH-selected Toybox tr must never be used on the daemon's cmdline.
        tr = self.bin / 'tr'
        tr.write_text('#!/bin/sh\necho used > "$FIXTURE_ROOT/unexpected-tr"\nexit 99\n')
        tr.chmod(0o755)
        stopped = self.run_command('stop')
        self.assertEqual(0, stopped.returncode, stopped.stdout + stopped.stderr)
        self.assertFalse((self.root / 'unexpected-tr').exists())

    def test_unverified_live_daemon_preserves_socket_and_blocks_restart(self):
        self.assertEqual(self.run_command('start').returncode, 0)
        self.common('stop_owned "$SUPERVISOR_PID" "$SUPERVISOR_SCRIPT"')
        pidfile = self.state / 'run/tailscaled.pid'
        original = pidfile.read_text()
        lines = original.splitlines()
        lines[3] = '/different-generation/tailscaled'
        pidfile.write_text('\n'.join(lines) + '\n')
        sock = self.state / 'run/tailscaled.sock'
        self.assertTrue(sock.exists())
        before = (self.root / 'starts').read_text()
        try:
            stop = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-daemon'), 'stop'],
                                  env=self.env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(stop.returncode, 0)
            self.assertTrue(pidfile.exists())
            self.assertTrue(sock.exists())
            start = subprocess.run(['/bin/sh', str(self.scripts / 'tailscale-daemon'), 'start'],
                                   env=self.env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(start.returncode, 0)
            self.assertTrue(sock.exists())
            self.assertEqual(before, (self.root / 'starts').read_text())
        finally:
            pidfile.write_text(original)

    def test_stop_failure_propagates_and_restart_does_not_start(self):
        daemon = self.scripts / 'tailscale-daemon'
        daemon.write_text('#!/bin/sh\ncase "$1" in stop) exit 9;; *) touch "$FIXTURE_ROOT/restarted";; esac\n')
        self.assertNotEqual(self.run_command('stop').returncode, 0)
        self.assertEqual((self.state / 'run/lifecycle').read_text().strip(), 'failed')
        self.assertNotEqual(self.run_command('restart').returncode, 0)
        self.assertFalse((self.root / 'restarted').exists())

    def test_lock_rejects_spoofed_inheritance_and_is_bounded(self):
        lock = self.state / 'run/control.lock'
        with lock.open('w') as handle:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = self.common('KST_LOCK_HELD=1; export KST_LOCK_HELD; with_control_lock true')
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertIn('lock', result.stderr.lower())

    def test_disabled_marker_does_not_start_daemon(self):
        (self.mod / 'disable').touch()
        self.assertNotEqual(self.run_command('start').returncode, 0)
        self.assertFalse((self.root / 'starts').exists())

    def test_duplicate_concurrent_start_is_singleton_and_stop_is_bounded(self):
        # Both callers serialize a complete launch. Allow that launch to finish
        # on loaded hosts; the separate lock-timeout test keeps its short limit.
        env = dict(self.env, KST_LOCK_TIMEOUT='8')
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.run_command('start', env=env), range(2)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len((self.root / 'starts').read_text().splitlines()), 1)
        started = time.monotonic()
        self.assertEqual(self.run_command('stop').returncode, 0)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(self.status()['components']['daemon'], 'stopped')

    def test_activation_inherited_lock_start_and_background_fd_close(self):
        result = self.common('with_control_lock "$BUNDLE_DIR/tailscale/scripts/tailscale-service" start')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.common('with_control_lock true')
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ['inotifyd.pid', 'tailscaled.pid', 'web.pid']:
            pid = (self.state / 'run' / name).read_text().splitlines()[0]
            self.assertFalse(Path('/proc') .joinpath(pid, 'fd/9').exists(), name)

    def test_only_inotifyd_holds_singleton_lock(self):
        self.start()
        time.sleep(0.3)
        inotifyd = (self.state / 'run/inotifyd.pid').read_text().splitlines()[0]
        holders = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if any(fd.resolve() == self.state / 'run/inotifyd.lock' for fd in (proc / 'fd').iterdir()):
                    holders.append(proc.name)
            except OSError:
                pass
        self.assertEqual(holders, [inotifyd])

    def test_background_processes_survive_callers_process_group_termination(self):
        ready = self.root / 'caller-ready'
        caller = subprocess.Popen(
            ['/bin/sh', '-c', '"$KST_SHELL" "$1" start || exit; : > "$2"; sleep 30',
             'test-caller', str(self.service), str(ready)],
            env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and caller.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists(), 'Caller failed to start runtime')
            for name in ['inotifyd', 'tailscaled-parent', 'web-parent', 'tailscaled-log', 'web-log']:
                pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
                self.assertEqual(pid, os.getsid(pid), name)
                self.assertEqual(pid, os.getpgid(pid), name)
                self.assertNotEqual(caller.pid, os.getsid(pid), name)
                self.assertFalse(Path(f'/proc/{pid}/fd/9').exists(), name)
            os.killpg(caller.pid, signal.SIGKILL)
            caller.wait(timeout=3)
            status = self.status()
            for name in ['inotifyd', 'daemon', 'web']:
                self.assertEqual('running', status['components'][name], name)
        finally:
            if caller.poll() is None:
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait(timeout=3)

    def test_forking_setsid_reports_actual_owned_pids(self):
        # Some setsid implementations fork when invoked as a group leader.
        wrapper = self.bin / 'setsid'
        wrapper.write_text('#!/usr/bin/env python3\nimport subprocess, sys\n'
                           'subprocess.Popen(sys.argv[1:], start_new_session=True)\n')
        wrapper.chmod(0o755)
        self.start()
        status = self.status()
        for name in ['inotifyd', 'daemon', 'web']:
            self.assertEqual('running', status['components'][name], name)
        for name in ['inotifyd', 'tailscaled-parent', 'web-parent']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            self.assertEqual(pid, os.getsid(pid), name)
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertEqual('stopped', self.status()['components']['daemon'])

    def test_timed_out_launch_cannot_start_after_stop_or_replacement(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'escape_app_cgroups "$$"', '''
if [ "$name" = tailscaled ] && [ -f "$FIXTURE_ROOT/delay-launch" ]; then
  rm -f "$FIXTURE_ROOT/delay-launch"
  sleep 3
fi
escape_app_cgroups "$$"'''))
        (self.root / 'delay-launch').touch()
        env = dict(self.env, KST_START_TIMEOUT='2')
        result = self.run_command('start', env=env)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / 'delay-launch').exists(), 'Timeout must reach the delayed daemon')
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertFalse((self.state / 'run/tailscaled.pid').exists())
        self.start()
        pid = (self.state / 'run/tailscaled.pid').read_text()
        time.sleep(3.2)
        self.assertEqual(1, len((self.root / 'starts').read_text().splitlines()))
        self.assertEqual(pid, (self.state / 'run/tailscaled.pid').read_text())
        self.assertEqual(0, self.run_command('stop').returncode)
        self.assertFalse((self.state / 'run/tailscaled.sock').exists())

    def test_inotify_launch_timeout_prevents_runtime_start(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'escape_app_cgroups "$$"', 'if [ "$name" = inotifyd ]; then sleep 3; fi\nescape_app_cgroups "$$"'))
        result = self.run_command('start', env=dict(self.env, KST_START_TIMEOUT='2'))
        self.assertNotEqual(0, result.returncode)
        time.sleep(3.2)
        status = self.status()
        for name in ['inotifyd', 'daemon', 'web']:
            self.assertEqual('stopped', status['components'][name], name)
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_late_setsid_child_cannot_join_a_new_launch_attempt(self):
        (self.root / 'delayed-launch.py').write_text('''import os, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['FIXTURE_ROOT'])
deadline = time.monotonic() + 10
while not (root / 'release-launch').exists():
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.01)
result = subprocess.run(sys.argv[1:])
(root / 'late-finished').touch()
sys.exit(result.returncode)
''')
        wrapper = self.bin / 'setsid'
        wrapper.write_text('''#!/usr/bin/env python3
import os, subprocess, sys
from pathlib import Path
root = Path(os.environ['FIXTURE_ROOT'])
marker = root / 'delay-launch'
command = sys.argv[1:]
if 'tailscaled' in command and marker.exists():
    marker.unlink()
    command = [sys.executable, str(root / 'delayed-launch.py'), *command]
subprocess.Popen(command, start_new_session=True)
''')
        wrapper.chmod(0o755)
        (self.root / 'delay-launch').touch()
        result = self.run_command('start', env=dict(self.env, KST_START_TIMEOUT='2'))
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((self.root / 'delay-launch').exists(), 'Timeout must reach the delayed daemon')
        self.assertEqual(0, self.run_command('stop').returncode)
        self.start()
        (self.root / 'release-launch').touch()
        deadline = time.monotonic() + 5
        while not (self.root / 'late-finished').exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue((self.root / 'late-finished').exists())
        self.assertEqual(1, len((self.root / 'starts').read_text().splitlines()))
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_accepted_but_stalled_exec_is_cancelled(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace(
            'case "$mode" in', 'if [ "$name" = tailscaled ]; then sleep 3; fi\ncase "$mode" in'))
        result = self.run_command('start')
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(0, self.run_command('stop').returncode)
        time.sleep(3.2)
        self.assertFalse((self.root / 'starts').exists())
        self.assertEqual([], list((self.state / 'run').glob('*.launch*')))

    def test_stop_cancels_launch_after_controller_is_killed(self):
        launcher = self.scripts / 'tailscale-launch'
        launcher.write_text(launcher.read_text().replace('case "$mode" in', '''
if [ "$name" = tailscaled ]; then
  : > "$FIXTURE_ROOT/accepted"
  sleep 3
fi
case "$mode" in'''))
        caller = subprocess.Popen(['/bin/sh', str(self.service), 'start'], env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while not (self.root / 'accepted').exists() and time.monotonic() < deadline:
                self.assertIsNone(caller.poll(), 'Controller exited before launcher acceptance')
                time.sleep(0.01)
            self.assertTrue((self.root / 'accepted').exists())
            os.killpg(caller.pid, signal.SIGKILL)
            caller.wait(timeout=3)
            self.assertEqual(0, self.run_command('stop').returncode)
            time.sleep(3.2)
            self.assertFalse((self.root / 'starts').exists())
            self.assertEqual([], list((self.state / 'run').glob('*.launch*')))
        finally:
            if caller.poll() is None:
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait(timeout=3)

    def test_pending_launch_cancellation_rejects_reused_pid(self):
        sleeper = subprocess.Popen(['sleep', '30'])
        try:
            handoff = self.state / 'run/tailscaled.launch.stale'
            handoff.mkdir()
            (handoff / 'owner').write_text(f'{sleeper.pid}\n1\n')
            result = self.run_command('stop')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIsNone(sleeper.poll())
            self.assertFalse(handoff.exists())
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=3)

    def test_pending_launch_retains_ownership_if_cancellation_fails(self):
        sleeper = subprocess.Popen(['sleep', '30'])
        try:
            result = self.common(f'''
              handoff="$RUN_DIR/tailscaled.launch.blocked"
              mkdir "$handoff"
              printf '%s\\n' {sleeper.pid} "$(process_starttime {sleeper.pid})" > "$handoff/owner"
              kill() {{ return 1; }}
              cancel_background "$handoff" && exit 1
              [ -f "$handoff/owner" ] && [ -f "$handoff/cancelled" ]
            ''')
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIsNone(sleeper.poll())
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=3)

    @unittest.skipUnless(shutil.which('busybox'), 'Install BusyBox for its setsid launcher')
    def test_busybox_setsid_detaches_runtime_and_restarted_web(self):
        self.env['KST_BUSYBOX'] = busybox_for_runtime(self.root / 'busybox')
        self.start()
        self.assertEqual(0, self.run_command('web-restart').returncode)
        for name in ['inotifyd', 'tailscaled-parent', 'web-parent', 'tailscaled-log', 'web-log']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            self.assertEqual(pid, os.getsid(pid), name)
            self.assertEqual(pid, os.getpgid(pid), name)

    def test_unavailable_setsid_logs_warning_and_still_starts(self):
        launcher = self.scripts / 'tailscale-launch'
        # Exercise the missing-utility branch without removing host utilities.
        launcher.write_text(launcher.read_text().replace(
            'elif command -v setsid >/dev/null 2>&1; then', 'elif false; then'))
        self.env['KST_BUSYBOX'] = str(self.bin / 'missing-busybox')
        self.start()
        self.assertEqual('running', self.status()['components']['inotifyd'])
        self.assertIn('setsid unavailable', (self.state / 'logs/supervisor.log').read_text())

    def test_launch_preserves_environment_and_records_context(self):
        inherited = {key: '/data/user/0/test.manager/cache' for key in
                     ['HOME', 'TMPDIR', 'TEMP', 'TMP', 'XDG_CACHE_HOME']}
        self.env.update(inherited)
        self.start()
        for name in ['inotifyd', 'tailscaled-parent', 'web-parent']:
            pid = int((self.state / 'run' / f'{name}.pid').read_text().splitlines()[0])
            environment = dict(item.split(b'=', 1) for item in
                               Path(f'/proc/{pid}/environ').read_bytes().split(b'\0') if b'=' in item)
            for key, value in inherited.items():
                self.assertEqual(value.encode(), environment[key.encode()])
        log = (self.state / 'logs/supervisor.log').read_text()
        for name in ['inotifyd', 'tailscaled', 'web']:
            self.assertIn(f'Launch {name} pid=', log)
        self.assertIn('cgroups=', log)

    def test_blocked_old_parent_cannot_restart_after_stop_and_new_start(self):
        import fcntl
        self.env['KST_LOCK_TIMEOUT'] = '10'
        self.start()
        parent = int((self.state / 'run/tailscaled-parent.pid').read_text().splitlines()[0])
        daemon = int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])
        lock = self.state / 'run/control.lock'
        with lock.open('w') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            os.kill(daemon, signal.SIGKILL)
            time.sleep(0.3)
            # Revoke intent while the old parent is blocked in flock.
            (self.state / 'run/wanted').write_text('0\n')
        self.assertEqual(0, self.run_command('stop').returncode)
        self.start()
        replacement = (self.state / 'run/tailscaled.pid').read_text()
        time.sleep(1.3)
        self.assertEqual(replacement, (self.state / 'run/tailscaled.pid').read_text())
        self.assertFalse(Path(f'/proc/{parent}').exists() and Path(f'/proc/{parent}/stat').read_text().split()[2] != 'Z')

    def test_truthful_status_address_routes_health_and_secret_projection(self):
        self.start()
        status = self.status()
        self.assertEqual(status['schemaVersion'], 2)
        self.assertEqual(status['components']['dataPlane'], 'running')
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(status))
        self.assertIsNone(status['runtime']['stagedVersion'])
        (self.root / 'addresses').write_text('')
        status = self.status()
        self.assertEqual(status['lifecycle'], 'degraded')
        self.assertEqual(status['components']['dataPlane'], 'stopped')
        (self.root / 'addresses').write_text('7: tailscale0 inet 100.100.1.1/32 scope global tailscale0\n')
        (self.root / 'routes').write_text('100.100.1.2 via 192.0.2.1 dev foreign0\n')
        self.assertEqual(self.status()['components']['dataPlane'], 'stopped')
        self.write_status(Health=['Fixture upstream warning'])
        self.assertIn('Fixture upstream warning', json.dumps(self.status()))

    def test_needs_login_is_not_daemon_crash_or_peer_route_requirement(self):
        self.write_status(backend='NeedsLogin')
        (self.root / 'routes').write_text('')
        self.start()
        status = self.status()
        self.assertEqual(status['components']['daemon'], 'running')
        self.assertEqual(status['components']['dataPlane'], 'unknown')
        self.assertIn('login', json.dumps(status['diagnostics']).lower())
        time.sleep(2)
        self.assertEqual(len((self.root / 'starts').read_text().splitlines()), 1)

    def test_android_login_reports_loopback_dns_failure_from_daemon_log(self):
        self.write_status(backend='NeedsLogin', peers=False)
        (self.root / 'android-runtime').touch()
        (self.state / 'logs').mkdir(exist_ok=True)
        (self.state / 'logs/tailscaled.log').write_text(
            'lookup controlplane.tailscale.com on [::1]:53: read udp: connection refused\n'
        )
        self.start()
        diagnostics = {item['code']: item for item in self.status()['diagnostics']}
        self.assertIn('android-resolver-unavailable', diagnostics)
        self.assertIn('DNS', diagnostics['android-resolver-unavailable']['message'])

    def test_android_native_uses_interface_binding_without_mark_route_dependency(self):
        self.write_status(backend='NeedsLogin', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        diagnostics = {item['code']: item for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', diagnostics)
        environment = json.loads((self.root / 'daemon-environment.json').read_text())
        self.assertEqual('true', environment['bind'])
        calls_file = self.root / 'ip-calls'
        calls = calls_file.read_text().splitlines() if calls_file.exists() else []
        self.assertNotIn('route get 1.1.1.1 mark 0x80000', calls)
        self.assertFalse(any(' route add ' in f' {call} ' or ' route replace ' in f' {call} '
                             for call in calls))

    def test_non_android_keeps_upstream_socket_selection(self):
        self.start()
        environment = json.loads((self.root / 'daemon-environment.json').read_text())
        self.assertIsNone(environment['bind'])

    def test_android_prepares_netfilter_before_native_start_and_preserves_identity_preferences(self):
        (self.root / 'android-runtime').touch()
        (self.state / 'tailscaled.state').write_text('EXISTING_IDENTITY')
        original = {'Hostname': 'existing-name', 'CorpDNS': True, 'RouteAll': True,
                    'ExitNodeID': 'existing-exit', 'AdvertiseRoutes': ['192.168.2.0/24'],
                    'NetfilterMode': 2, 'Persist': {'PrivateNodeKey': 'PRIVATE_SENTINEL'}}
        (self.root / 'prefs.json').write_text(json.dumps(original))
        self.start()
        modes = [json.loads(line) for line in (self.root / 'daemon-modes').read_text().splitlines()]
        self.assertEqual([{'tun': 'userspace-networking', 'netfilter': 2},
                          {'tun': 'tailscale0', 'netfilter': 0}], modes)
        self.assertEqual('EXISTING_IDENTITY', (self.state / 'tailscaled.state').read_text())
        self.assertEqual(original | {'NetfilterMode': 0}, json.loads((self.root / 'prefs.json').read_text()))
        sets = [json.loads(line) for line in (self.root / 'sets').read_text().splitlines()]
        self.assertEqual([['--socket=' + str(self.state / 'run/tailscaled.sock'),
                           'set', '--netfilter-mode=off']], sets)
        self.assertIn('netfilter-forwarding-unmanaged', {d['code'] for d in self.status()['diagnostics']})
        # A user or profile may change preferences while running. The next
        # restart must prepare them again, rather than trust an old marker.
        (self.root / 'prefs.json').write_text(json.dumps(original))
        self.assertIn('netfilter-conflict', {d['code'] for d in self.status()['diagnostics']})
        self.assertEqual(0, self.run_command('restart').returncode)
        modes = [json.loads(line) for line in (self.root / 'daemon-modes').read_text().splitlines()]
        self.assertEqual(modes[:2], modes[2:])
        self.assertNotIn('PRIVATE_SENTINEL', self.run_command('logs').stdout)

    def test_android_netfilter_failure_never_starts_native_tun(self):
        (self.root / 'android-runtime').touch()
        for failure in ['netfilter-set-fail', 'netfilter-set-ignored']:
            with self.subTest(failure=failure):
                (self.root / failure).touch()
                (self.root / 'prefs.json').write_text(json.dumps({'NetfilterMode': 2}))
                self.assertNotEqual(0, self.run_command('start').returncode)
                self.assertEqual('failed', self.status()['lifecycle'])
                self.assertEqual('stopped', self.status()['components']['daemon'])
                self.assertFalse((self.state / 'run/tailscaled.pid').exists())
                self.assertFalse((self.state / 'run/tailscaled-log.pid').exists())
                modes = [json.loads(line)['tun'] for line in (self.root / 'daemon-modes').read_text().splitlines()]
                self.assertTrue(all(mode == 'userspace-networking' for mode in modes))
                (self.root / failure).unlink()

    def test_android_netfilter_on_is_an_explicit_opt_in(self):
        (self.root / 'android-runtime').touch()
        self.set_config(self.config.replace('NETFILTER_MODE=off', 'NETFILTER_MODE=on'))
        self.start()
        self.assertEqual(2, self.status()['prefs']['NetfilterMode'])
        self.assertIn('--netfilter-mode=on', (self.root / 'sets').read_text())

    def test_fresh_android_memory_only_prefs_are_applied_before_login(self):
        (self.root / 'android-runtime').touch()
        (self.root / 'memory-only-prefs').touch()
        self.write_status(backend='NeedsLogin', peers=False)
        self.set_config(self.config.replace('WEB_AUTOSTART=true', 'WEB_AUTOSTART=false'))
        self.start()
        status = self.status()
        self.assertEqual('NeedsLogin', status['tailscale']['BackendState'])
        self.assertEqual(0, status['prefs']['NetfilterMode'])
        self.assertEqual('stopped', status['components']['web'])
        sets = [json.loads(line) for line in (self.root / 'sets').read_text().splitlines()]
        self.assertEqual(2, sum('--netfilter-mode=off' in args for args in sets))
        self.assertEqual(0, self.run_command('web-restart').returncode)
        self.assertEqual(0, self.status()['prefs']['NetfilterMode'])

    def test_final_android_netfilter_failure_stops_native_and_keeps_panel_closed(self):
        (self.root / 'android-runtime').touch()
        (self.root / 'memory-only-prefs').touch()
        (self.root / 'netfilter-final-fail').touch()
        self.write_status(backend='NeedsLogin', peers=False)
        self.assertNotEqual(0, self.run_command('start').returncode)
        status = self.status()
        self.assertTrue(all(status['components'][key] == 'stopped' for key in ['daemon', 'web', 'dataPlane']))
        self.assertFalse((self.state / 'run/tailscaled.pid').exists())
        self.assertFalse((self.state / 'run/tailscaled-log.pid').exists())
        modes = [json.loads(line)['tun'] for line in (self.root / 'daemon-modes').read_text().splitlines()]
        self.assertEqual(['userspace-networking', 'tailscale0'], modes)

    def test_panel_stays_off_until_requested_and_restart_resets_demand(self):
        self.set_config(self.config.replace('WEB_AUTOSTART=true', 'WEB_AUTOSTART=false'))
        self.start()
        time.sleep(1.2)
        status = self.status()
        self.assertEqual('running', status['lifecycle'])
        self.assertEqual('stopped', status['components']['web'])
        self.assertNotIn('web-unavailable', {d['code'] for d in status['diagnostics']})
        self.assertFalse(status['webRequested'])
        for name in ['web.pid', 'web-log.pid', 'web.fifo']:
            self.assertFalse((self.state / 'run' / name).exists())
        self.assertEqual(0, self.run_command('web-restart').returncode)
        self.assertEqual('running', self.status()['components']['web'])
        self.assertTrue(self.status()['webRequested'])
        pid = int((self.state / 'run/web.pid').read_text().splitlines()[0])
        os.kill(pid, signal.SIGKILL)
        time.sleep(2.2)
        self.assertEqual('running', self.status()['components']['web'])
        self.assertEqual(0, self.run_command('web-stop').returncode)
        time.sleep(1.2)
        self.assertEqual('stopped', self.status()['components']['web'])
        self.assertEqual(0, self.run_command('web-restart').returncode)
        self.assertEqual(0, self.run_command('restart').returncode)
        self.assertEqual('stopped', self.status()['components']['web'])
        self.assertFalse((self.state / 'run/web-wanted').exists())

    def test_legacy_idle_settings_adopt_new_defaults_without_rewriting_config(self):
        legacy = 'MODE=native\nSUPERVISOR_INTERVAL=5\n'
        self.set_config(legacy)
        result = self.common('load_config && printf "%s %s %s %s" "$SUPERVISOR_INTERVAL" "$SUMMARY_INTERVAL" "$WEB_AUTOSTART" "$NETFILTER_MODE"')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('30 300 false off', result.stdout)
        self.assertEqual(legacy, (self.state / 'config/module.conf').read_text())
        self.set_config(legacy + 'SUMMARY_INTERVAL=600\nWEB_AUTOSTART=true\n')
        result = self.common('load_config && printf "%s %s %s" "$SUPERVISOR_INTERVAL" "$SUMMARY_INTERVAL" "$WEB_AUTOSTART"')
        self.assertEqual('5 600 true', result.stdout)

    def test_invalid_power_settings_are_rejected(self):
        for setting in ['WEB_AUTOSTART=maybe', 'NETFILTER_MODE=nodivert', 'SUMMARY_INTERVAL=5']:
            self.set_config(setting + '\n')
            self.assertNotEqual(0, self.run_command('start').returncode, setting)
        self.assertFalse((self.root / 'starts').exists())

    def test_parent_wait_is_interruptible_in_supported_shells(self):
        shells = ['/bin/sh', shutil.which('mksh')]
        if shutil.which('busybox'):
            ash = self.bin / 'ash-shell'
            ash.write_text('#!/bin/sh\nexec "' + shutil.which('busybox') + '" sh "$@"\n')
            ash.chmod(0o755)
            shells.append(str(ash))
        for shell in shells:
            if not shell:
                continue
            with self.subTest(shell=shell):
                self.set_config(self.config.replace('SUPERVISOR_INTERVAL=1', 'SUPERVISOR_INTERVAL=300'))
                env = dict(self.env, KST_SHELL=shell)
                self.assertEqual(0, self.run_command('start', env=env).returncode)
                time.sleep(1)
                pid = int((self.state / 'run/tailscaled-parent.pid').read_text().splitlines()[0])
                children = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
                self.assertEqual(1, len(children))
                started = time.monotonic()
                self.assertEqual(0, self.run_command('stop', env=env).returncode)
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual('stopped', self.status()['components']['daemon'])

    def test_running_android_does_not_treat_mark_probe_as_login_failure(self):
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_authenticated_android_starting_does_not_report_login_route_failure(self):
        self.write_status(backend='Starting', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_android_no_state_during_startup_does_not_report_route_failure(self):
        self.write_status(backend='NoState', peers=False)
        (self.root / 'android-runtime').touch()
        (self.root / 'marked-route-fail').touch()
        self.start()
        codes = {item['code'] for item in self.status()['diagnostics']}
        self.assertNotIn('android-marked-route-unreachable', codes)

    def test_cli_timeout_and_malformed_json_are_visible(self):
        self.start()
        (self.root / 'cli-hang').touch()
        started = time.monotonic()
        status = self.status()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(status['tailscale'])
        self.assertEqual(status['lifecycle'], 'degraded')
        self.assertTrue(status['diagnostics'])
        (self.root / 'cli-hang').unlink()
        (self.root / 'status.json').write_text('{"BackendState":"Running",broken}')
        self.assertIsNone(self.status()['tailscale'])

    def test_fresh_defaults_before_login_and_imported_prefs_untouched(self):
        self.write_status(backend='NeedsLogin', peers=False)
        self.start()
        sets = (self.root / 'sets').read_text()
        for argument in ['--accept-dns=false', '--accept-routes=false', '--exit-node=', '--advertise-routes=', '--hostname=fixture-phone']:
            self.assertIn(argument, sets)
        self.run_command('stop')
        (self.root / 'sets').unlink()
        self.start()
        self.assertFalse((self.root / 'sets').exists())

    def test_existing_identity_never_rewrites_preferences(self):
        (self.state / 'tailscaled.state').write_text('IMPORTED')
        (self.root / 'prefs.json').write_text(json.dumps({'Hostname': 'admin-name', 'CorpDNS': True, 'RouteAll': True}))
        self.start()
        self.assertFalse((self.root / 'sets').exists())
        self.assertIn('dns', json.dumps(self.status()['diagnostics']).lower())

    def test_unusable_display_name_falls_back_to_android_product(self):
        (self.root / 'device-name').write_text('***')
        self.start()
        self.assertIn('--hostname=fixture-product', (self.root / 'sets').read_text())

    def test_enable_failure_preserves_enabled_intent(self):
        (self.mod / 'disable').touch()
        (self.root / 'daemon-fail').touch()
        self.assertNotEqual(self.run_command('enable').returncode, 0)
        self.assertFalse((self.mod / 'disable').exists())
        self.assertEqual(self.status()['lifecycle'], 'failed')

    def test_crash_recovery_backoff_and_no_foreign_network_mutation(self):
        self.start()
        pid = int((self.state / 'run/tailscaled.pid').read_text().splitlines()[0])
        (self.root / 'daemon-fail').touch()
        os.kill(pid, signal.SIGKILL)
        time.sleep(8)
        starts = list(map(float, (self.root / 'starts').read_text().splitlines()))
        self.assertGreaterEqual(len(starts), 3)
        gaps = [b - a for a, b in zip(starts[1:], starts[2:])]
        self.assertGreaterEqual(gaps[-1], 1.8)
        self.assertLessEqual(len(starts), 5)
        (self.root / 'daemon-fail').unlink()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.status()['components']['daemon'] == 'running':
                break
            time.sleep(0.3)
        self.assertEqual(self.status()['components']['daemon'], 'running')
        calls = (self.root / 'ip-calls').read_text()
        self.assertNotRegex(calls, r'\b(flush|replace|del)\b')

    def test_logs_are_bounded_and_redacted(self):
        (self.state / 'logs').mkdir()
        (self.state / 'logs/tailscaled.log').write_text(('https://login.tailscale.com/a/SECRET tskey-auth-SECRET privkey:SECRET\n' * 20000))
        result = self.run_command('logs')
        self.assertEqual(result.returncode, 0)
        self.assertLess(len(result.stdout), 40000)
        self.assertNotIn('SECRET', result.stdout)

    def test_log_writer_has_a_real_disk_limit(self):
        target = self.state / 'logs/fixture.log'
        target.parent.mkdir()
        engines = [['awk']]
        if shutil.which('busybox'):
            engines.append([shutil.which('busybox'), 'awk'])
        for engine in engines:
            for persistent in ['0', '1']:
                with self.subTest(engine=engine, persistent=persistent):
                    result = subprocess.run(engine + ['-v', 'persistent=' + persistent, '-v', 'destination=' + str(target), '-f', str(self.scripts / 'log-filter.awk')], input=('x' * 1000 + '\n') * 1000 + 'tskey-auth-SECRET\nlast line\n', text=True, capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertLessEqual(target.stat().st_size, 262144)
                    self.assertTrue(target.read_text().endswith('[REDACTED sensitive log entry]\nlast line\n'))

    def test_json_escape_round_trips_control_characters(self):
        value = 'quote " slash \\ tab\t cr\r newline\nend'
        result = self.common("json_escape '" + value + "'")
        self.assertEqual(json.loads('"' + result.stdout + '"'), value)

    def test_json_parser_rejects_duplicate_keys_and_malformed_literals(self):
        for text in ['{"BackendState":"Running","BackendState":"Stopped"}', '{"BackendState":"Running","x":01}', '{"BackendState":"Running","x":[1,]}', '{"BackendState":"Running"} garbage']:
            result = subprocess.run(['awk', '-v', 'action=status', '-f', str(self.scripts / 'json.awk')], input=text, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0, text)

    def test_busybox_applets_are_used_when_provided(self):
        busybox = self.bin / 'busybox'
        busybox.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$FIXTURE_ROOT/applets"\nexec "$@"\n')
        busybox.chmod(0o755)
        self.env['KST_BUSYBOX'] = str(busybox)
        self.start()
        self.assertIn('awk', (self.root / 'applets').read_text().splitlines())

    def test_enable_then_concurrent_start_stop_preserves_singleton(self):
        self.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.run_command, ['start', 'stop']))
        self.assertTrue(all(result.returncode == 0 for result in results), [(result.returncode, result.stdout, result.stderr) for result in results])
        live = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                arguments = (proc / 'cmdline').read_bytes().split(b'\0')
                if str(self.bin / 'tailscaled').encode() in arguments and str(self.scripts / 'tailscale-process').encode() not in arguments:
                    live.append(proc.name)
            except OSError:
                pass
        self.assertLessEqual(len(live), 1)


if __name__ == '__main__':
    unittest.main()
