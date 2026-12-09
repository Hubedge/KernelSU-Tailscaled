import os
import shutil
import signal
import socket
import subprocess
import time
import unittest
from pathlib import Path

from tests import test_runtime_behavior


@unittest.skipUnless(os.name == "posix" and Path("/proc").exists(), "Linux events required")
class EventLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.runtime = test_runtime_behavior.RuntimeBehaviorTests()
        self.runtime.setUp()
        self.addCleanup(self.runtime.tearDown)
        self.root = self.runtime.root
        self.state = self.runtime.state
        self.mod = self.runtime.mod
        self.run = self.runtime.run_command
        self.status = self.runtime.status

    def eventually(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if predicate():
                    return
            except (FileNotFoundError, ProcessLookupError):
                pass
            time.sleep(0.05)
        self.fail("Expected event did not complete")

    def pid(self, name):
        return int((self.state / "run" / f"{name}.pid").read_text().splitlines()[0])

    def test_general_boot_starts_inotifyd_while_disabled_then_enable_starts_daemon(self):
        self.mod.joinpath("disable").touch()
        getprop = self.runtime.bin / "getprop"
        getprop.write_text("#!/bin/sh\nprintf '1\\n'\n")
        controller = self.mod / "control.sh"
        controller.write_text('''#!/bin/sh
if [ "$1" = boot ]; then
  [ ! -f "$MODDIR/disable" ] || exit 0
  set -- start
fi
exec "$KST_SHELL" "$BUNDLE_DIR/tailscale/scripts/tailscale-service" "$@"
''')
        result = subprocess.run(["sh", str(test_runtime_behavior.ROOT / "scripts/service-entry.sh")],
                                env=self.runtime.env, capture_output=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse((self.root / "starts").exists())
        self.assertEqual("running", self.status()["components"]["inotifyd"])
        self.mod.joinpath("disable").unlink()
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")

    def test_explicit_stop_keeps_inotifyd_and_revokes_recovery(self):
        self.runtime.start()
        inotifyd = self.pid("inotifyd")
        self.assertEqual(0, self.run("stop").returncode)
        starts = (self.root / "starts").read_text()
        self.mod.joinpath("unrelated").touch()
        time.sleep(1.2)
        self.assertEqual(inotifyd, self.pid("inotifyd"))
        self.assertEqual(starts, (self.root / "starts").read_text())
        self.assertEqual("stopped", self.status()["components"]["daemon"])
        self.assertEqual("running", self.status()["components"]["inotifyd"])

    def test_rename_disable_and_remove_flags_are_resolved_from_current_state(self):
        self.runtime.start()
        temporary = self.mod / ".disable-new"
        temporary.touch()
        temporary.rename(self.mod / "disable")
        self.eventually(lambda: self.status()["components"]["daemon"] == "stopped")
        (self.mod / "disable").rename(self.mod / ".disable-old")
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")
        (self.mod / "remove").touch()
        self.eventually(lambda: self.status()["components"]["daemon"] == "stopped")
        self.assertEqual("running", self.status()["components"]["inotifyd"])

    def test_directory_replacement_reattaches_inotifyd(self):
        self.runtime.start()
        original = self.pid("inotifyd")
        old = self.root / "old-module"
        self.mod.rename(old)
        shutil.copytree(old, self.mod)
        self.eventually(lambda: self.pid("inotifyd") != original)
        (self.mod / "disable").touch()
        self.eventually(lambda: self.status()["components"]["daemon"] == "stopped")
        (self.mod / "disable").unlink()
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")

    def test_requested_web_recovers_and_web_stop_suppresses_recovery(self):
        self.runtime.start()
        original = self.pid("web")
        os.kill(original, signal.SIGKILL)
        self.eventually(lambda: self.pid("web") != original and
                        self.status()["components"]["web"] == "running")
        self.assertEqual(0, self.run("web-stop").returncode)
        time.sleep(1.2)
        self.assertEqual("stopped", self.status()["components"]["web"])
        self.assertEqual("running", self.status()["components"]["daemon"])

    def test_recovery_exhausts_five_attempts_and_restart_resets_budget(self):
        self.runtime.start()
        (self.root / "daemon-fail").touch()
        os.kill(self.pid("tailscaled"), signal.SIGKILL)
        self.eventually(lambda: (self.state / "run/tailscaled-recovery-failure").exists()
                        and (self.state / "run/tailscaled-recovery-failure").read_text() == "exhausted\n",
                        timeout=35)
        self.assertEqual(6, len((self.root / "starts").read_text().splitlines()))
        self.assertEqual("failed", self.status()["lifecycle"])
        self.assertIn("recovery-exhausted", [d["code"] for d in self.status()["diagnostics"]])
        starts = (self.root / "starts").read_text()
        time.sleep(1.2)
        self.assertEqual(starts, (self.root / "starts").read_text())
        (self.root / "daemon-fail").unlink()
        self.assertEqual(0, self.run("restart").returncode)
        self.assertEqual("running", self.status()["components"]["daemon"])
        self.assertFalse((self.state / "run/tailscaled-recovery-failure").exists())

    def test_stop_interrupts_recovery_backoff(self):
        self.runtime.start()
        (self.root / "daemon-fail").touch()
        os.kill(self.pid("tailscaled"), signal.SIGKILL)
        self.eventually(lambda: (self.state / "run/tailscaled-recovery-failure").exists())
        self.assertEqual(0, self.run("stop").returncode)
        starts = (self.root / "starts").read_text()
        time.sleep(1.2)
        self.assertEqual(starts, (self.root / "starts").read_text())
        self.assertEqual("stopped", self.status()["components"]["daemon"])

    def test_delayed_flag_callback_cannot_undo_explicit_stop(self):
        self.runtime.start()
        self.assertEqual(0, self.run("disable").returncode)
        self.assertEqual(0, self.run("enable").returncode)
        self.assertEqual(0, self.run("stop").returncode)
        self.assertEqual(0, self.run("module-event").returncode)
        self.assertEqual("stopped", self.status()["components"]["daemon"])

    def test_android_crash_recovery_prepares_netfilter_before_native_tun(self):
        (self.root / "android-runtime").touch()
        self.runtime.start()
        original = self.pid("tailscaled")
        os.kill(original, signal.SIGKILL)
        self.eventually(lambda: self.pid("tailscaled") != original and
                        self.status()["lifecycle"] == "running")
        import json
        modes = [json.loads(line) for line in (self.root / "daemon-modes").read_text().splitlines()]
        self.assertEqual(["userspace-networking", "tailscale0"] * 2, [m["tun"] for m in modes])
        self.assertTrue(all(m["netfilter"] == 0 for m in modes if m["tun"] == "tailscale0"))

    def test_stable_operation_resets_recovery_budget(self):
        script = self.runtime.scripts / "tailscale-process"
        script.write_text(script.read_text().replace("-ge 300", "-ge 1")
                          .replace('"$failures" -ge 5', '"$failures" -ge 1'))
        self.runtime.start()
        for _ in range(2):
            time.sleep(1.2)
            old = self.pid("tailscaled")
            os.kill(old, signal.SIGKILL)
            self.eventually(lambda: self.pid("tailscaled") != old and
                            self.status()["lifecycle"] == "running")
        self.assertEqual(3, len((self.root / "starts").read_text().splitlines()))

    def test_uninstall_stops_inotifyd_removes_owned_hook_and_preserves_identity(self):
        self.runtime.start()
        service_dir = self.root / "service.d"
        service_dir.mkdir()
        hook = service_dir / "kernelsu-tailscaled.sh"
        shutil.copy(test_runtime_behavior.ROOT / "scripts/service-entry.sh", hook)
        uninstall = self.mod / "uninstall.sh"
        shutil.copy(test_runtime_behavior.ROOT / "uninstall.sh", uninstall)
        identity = self.state / "tailscaled.state"
        original = identity.read_bytes()
        env = dict(self.runtime.env, KST_SERVICE_DIR=str(service_dir))
        result = subprocess.run(["sh", str(uninstall)], env=env, capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertFalse(hook.exists())
        self.assertEqual("stopped", self.status()["components"]["inotifyd"])
        self.assertEqual("stopped", self.status()["components"]["daemon"])
        self.assertEqual(original, identity.read_bytes())

    @unittest.skipUnless(shutil.which("mksh"), "Android mksh required")
    def test_mksh_recovers_child_and_stops_during_blocked_wait(self):
        self.runtime.env["KST_SHELL"] = shutil.which("mksh")
        self.runtime.start()
        old = self.pid("tailscaled")
        os.kill(old, signal.SIGKILL)
        self.eventually(lambda: self.pid("tailscaled") != old and
                        self.status()["lifecycle"] == "running")
        started = time.monotonic()
        self.assertEqual(0, self.run("stop").returncode)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual("stopped", self.status()["components"]["daemon"])

    def test_userspace_helper_exit_recovers_only_owned_route(self):
        shutil.copy(test_runtime_behavior.ROOT / "tests/runtime/fake_runtime.py",
                    self.runtime.bin / "hev-socks5-tunnel")
        (self.runtime.bin / "hev-socks5-tunnel").chmod(0o755)
        with socket.socket() as socks:
            socks.bind(("127.0.0.1", 0))
            socks.listen(128)
            port = socks.getsockname()[1]
            self.runtime.set_config(self.runtime.config.replace("MODE=native", "MODE=userspace")
                                    .replace("127.0.0.1:1055", f"127.0.0.1:{port}"))
            self.runtime.start()
            old = self.pid("tunnel")
            os.kill(old, signal.SIGKILL)
            self.eventually(lambda: self.pid("tunnel") != old and
                            self.status()["lifecycle"] == "running")
            calls = (self.root / "ip-calls").read_text().splitlines()
            changes = [line for line in calls if line.startswith(("route add ", "route del "))]
            self.assertEqual([
                "route add 100.64.0.0/10 dev tailscale0 metric 5",
                "route del 100.64.0.0/10 dev tailscale0 metric 5",
                "route add 100.64.0.0/10 dev tailscale0 metric 5",
            ], changes)

    def test_idle_state_has_no_periodic_queries_or_file_writes(self):
        self.runtime.start()
        watched = [self.state / "run", self.state / "logs",
                   self.state / "run/control.lock", self.root / "ip-calls",
                   self.root / "sets", self.state / "run/lifecycle"]
        time.sleep(0.2)
        before = {p: p.stat().st_mtime_ns if p.exists() else None for p in watched}
        time.sleep(2.2)
        self.assertEqual(before, {p: p.stat().st_mtime_ns if p.exists() else None for p in watched})

    def test_install_update_marker_triggers_finalization_without_timer(self):
        controller = self.mod / "control.sh"
        controller.write_text(controller.read_text().replace(
            'exec "$KST_SHELL"',
            'if [ "$1" = install-finalize ]; then echo finalize >> "$FIXTURE_ROOT/finalized"; exit 0; fi\nexec "$KST_SHELL"'))
        self.runtime.start()
        (self.mod / "update").touch()
        self.eventually(lambda: (self.root / "finalized").exists())
        (self.mod / "update").unlink()
        time.sleep(0.3)
        self.assertEqual(["finalize"], (self.root / "finalized").read_text().splitlines())

    def test_rapid_flags_finish_in_current_enabled_state(self):
        self.runtime.start()
        for _ in range(8):
            (self.mod / "disable").touch()
            (self.mod / "disable").unlink()
        self.eventually(lambda: self.status()["lifecycle"] == "running")
        daemon = self.pid("tailscaled")
        parent = self.pid("tailscaled-parent")
        self.assertEqual([str(daemon)], Path(f"/proc/{parent}/task/{parent}/children").read_text().split())

    @unittest.skipUnless(os.environ.get("KST_TEST_INOTIFY_BUSYBOX"), "Real BusyBox inotifyd binary required")
    def test_busybox_replacement_keeps_inotifyd_healthy_and_switching(self):
        import shlex
        directory = self.runtime.bin / "replaceable"
        directory.mkdir()
        binary = directory / "busybox"
        shutil.copyfile(os.environ["KST_TEST_INOTIFY_BUSYBOX"], binary)
        binary.chmod(0o755)
        (self.runtime.bin / "inotifyd").write_text(
            '#!/bin/sh\nexec ' + shlex.quote(str(binary)) + ' inotifyd "$@"\n')
        self.runtime.start()
        original = self.pid("inotifyd")
        record = self.state / "run/inotifyd.pid"
        # Reproduce the actual beta.1 record as well as its deleted executable.
        record.write_text('\n'.join(record.read_text().splitlines()[:5]) + '\n')
        replacement = self.runtime.bin / "new-busybox"
        shutil.copyfile(binary, replacement)
        replacement.chmod(0o755)
        replacement.replace(binary)
        self.assertTrue(str(Path(f"/proc/{original}/exe").readlink()).endswith(" (deleted)"))
        self.assertEqual("running", self.status()["components"]["inotifyd"])
        self.assertEqual(0, self.run("inotify-start").returncode)
        self.assertEqual(original, self.pid("inotifyd"))
        (self.mod / "disable").touch()
        self.eventually(lambda: self.status()["components"]["daemon"] == "stopped")
        (self.mod / "disable").unlink()
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")
        self.assertEqual(0, self.run("inotify-stop").returncode)
        self.assertEqual("stopped", self.status()["components"]["inotifyd"])

    @unittest.skipUnless(os.environ.get("KST_TEST_INOTIFY_BUSYBOX"), "Real BusyBox inotifyd binary required")
    def test_upgrade_stops_beta1_processes_after_busybox_replacement(self):
        import shlex
        directory = self.runtime.bin / "replaceable"
        directory.mkdir()
        binary = directory / "busybox"
        shutil.copyfile(os.environ["KST_TEST_INOTIFY_BUSYBOX"], binary)
        binary.chmod(0o755)
        (self.runtime.bin / "inotifyd").write_text(
            '#!/bin/sh\nexec ' + shlex.quote(str(binary)) + ' inotifyd "$@"\n')
        self.runtime.start()
        record = self.state / "run/inotifyd.pid"
        record.write_text('\n'.join(record.read_text().splitlines()[:5]) + '\n')
        replacement = directory / "new"
        shutil.copyfile(binary, replacement)
        replacement.chmod(0o755)
        replacement.replace(binary)
        # Install beta.1's strict executable-path comparison in the old runtime.
        old_common = self.runtime.scripts / "common.sh"
        old_common.write_text(old_common.read_text().replace(
            '[ -n "$start" ] && [ "$actual_executable" = "$executable (deleted)" ] || return 1',
            'return 1'))
        self.assertNotEqual(0, self.run("inotify-stop").returncode)
        code = '''
          . "$KST_NEW_COMMON"
          . "$KST_NEW_ACTIVATION"
          kst_runtime() { "$KST_SHELL" "$1/tailscale/scripts/tailscale-service" "$2" 9>&9; }
          with_control_lock kst_stop_generation "$BUNDLE_DIR"
        '''
        env = dict(self.runtime.env,
                   KST_NEW_COMMON=str(test_runtime_behavior.ROOT / "tailscale/scripts/common.sh"),
                   KST_NEW_ACTIVATION=str(test_runtime_behavior.ROOT / "scripts/activate-runtime.sh"))
        result = subprocess.run(["sh", "-c", code], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        for name in ["inotifyd", "tailscaled", "tailscaled-parent", "web", "web-parent"]:
            self.assertFalse((self.state / "run" / f"{name}.pid").exists(), name)
