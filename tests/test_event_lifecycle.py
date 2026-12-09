import hashlib
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest

from tests.runtime.harness import ROOT
from tests.support import replace_once


@pytest.mark.skipif(os.name != "posix" or not Path("/proc").exists(), reason="Linux events required")
class TestEventLifecycle:
    @pytest.fixture(autouse=True)
    def setup_runtime(self, runtime):
        self.runtime = runtime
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
        pytest.fail("Expected event did not complete")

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
        result = subprocess.run(["sh", str(ROOT / "scripts/service-entry.sh")],
                                env=self.runtime.env, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert not (self.root / "starts").exists()
        assert self.status()["components"]["inotifyd"] == "running"
        self.mod.joinpath("disable").unlink()
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")

    def test_explicit_stop_keeps_inotifyd_and_revokes_recovery(self):
        self.runtime.start()
        inotifyd = self.pid("inotifyd")
        assert self.run("stop").returncode == 0
        starts = (self.root / "starts").read_text()
        self.mod.joinpath("unrelated").touch()
        time.sleep(1.2)
        assert inotifyd == self.pid("inotifyd")
        assert starts == (self.root / "starts").read_text()
        assert self.status()["components"]["daemon"] == "stopped"
        assert self.status()["components"]["inotifyd"] == "running"

    @pytest.mark.parametrize("shell", ["sh", "mksh"])
    def test_background_users_hold_bundle_and_engine_leases(self, shell):
        executable = shutil.which(shell)
        if not executable:
            pytest.skip("Requested shell unavailable")
        self.runtime.env["KST_SHELL"] = executable
        (self.runtime.bundle / "engine-version").write_text("1.104.2\n")
        engine = self.state / "engines" / ("1.106.0-arm64-" + "c" * 64)
        (engine / "bin").mkdir(parents=True)
        for name in ("tailscale", "tailscaled"):
            shutil.copy(self.runtime.bin / name, engine / "bin" / name)
        (engine / "engine-version").write_text("1.106.0\n")
        (engine / "engine.sha256").write_text("".join(
            f"{hashlib.sha256((engine / name).read_bytes()).hexdigest()}  {name}\n"
            for name in ("bin/tailscale", "bin/tailscaled", "engine-version")
        ))
        (self.state / "engine-current").symlink_to(engine)
        self.runtime.start()
        for directory in (self.runtime.bundle, engine):
            result = subprocess.run(["flock", "-xn", str(directory), "true"], timeout=5)
            assert result.returncode == 1
        assert self.run("stop").returncode == 0
        # The watcher must keep its handler bundle without pinning an old engine.
        assert self.status()["components"]["inotifyd"] == "running"
        result = subprocess.run(["flock", "-xn", str(self.runtime.bundle), "true"], timeout=5)
        assert result.returncode == 1
        subprocess.run(["flock", "-x", "-w", "5", str(engine), "true"], check=True, timeout=6)
        assert self.run("inotify-stop").returncode == 0
        subprocess.run(["flock", "-x", "-w", "5", str(self.runtime.bundle), "true"],
                       check=True, timeout=6)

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
        assert self.status()["components"]["inotifyd"] == "running"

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

    @pytest.mark.parametrize("autostart", [True, False], ids=["autostart", "on-demand"])
    def test_web_demand_recovery_stop_and_restart(self, autostart):
        self.runtime.set_config(self.runtime.config.replace(
            "WEB_AUTOSTART=true", f"WEB_AUTOSTART={str(autostart).lower()}"))
        self.runtime.start()
        daemon = self.pid("tailscaled")
        if not autostart:
            self.assert_panel_off()
            assert self.run("web-restart").returncode == 0
        assert self.status()["webRequested"]
        assert self.status()["components"]["web"] == "running"
        original = self.pid("web")
        os.kill(original, signal.SIGKILL)
        self.eventually(lambda: self.pid("web") != original and
                        self.status()["components"]["web"] == "running")
        assert self.pid("tailscaled") == daemon
        assert self.run("web-stop").returncode == 0
        self.assert_panel_off()
        assert self.pid("tailscaled") == daemon
        assert self.run("web-restart").returncode == 0
        assert self.run("restart").returncode == 0
        assert not (self.state / "run/web-wanted").exists()
        if autostart:
            assert self.status()["webRequested"]
            assert self.status()["components"]["web"] == "running"
        else:
            self.assert_panel_off()

    def assert_panel_off(self):
        # Observe beyond the first recovery delay; a single stopped snapshot can
        # miss an unauthorized restart queued by the previous panel parent.
        deadline = time.monotonic() + 1.2
        while True:
            status = self.status()
            assert status["lifecycle"] == "running"
            assert status["components"]["web"] == "stopped"
            assert status["components"]["daemon"] == "running"
            assert not status["webRequested"]
            assert "web-unavailable" not in {d["code"] for d in status["diagnostics"]}
            for name in ["web.pid", "web-parent.pid", "web-log.pid", "web.fifo"]:
                assert not (self.state / "run" / name).exists()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    @pytest.mark.parametrize("shell", ["sh", "dash", "mksh"])
    def test_delayed_child_exec_records_the_executable_after_start_and_recovery(self, shell):
        executable = shutil.which(shell)
        if not executable:
            pytest.skip("Requested shell unavailable")
        self.runtime.env["KST_SHELL"] = executable
        script = self.runtime.scripts / "tailscale-process"
        replace_once(script,
            '  "$@" 9>&- 8>&- 7>&- 6>&6 5>&5 > "$fifo" 2>&1 &',
            '  (sleep 0.2; exec "$@") 9>&- 8>&- 7>&- 6>&6 5>&5 > "$fifo" 2>&1 &',
        )
        self.runtime.start()
        old = self.pid("tailscaled")
        assert self.status()["lifecycle"] == "running"
        os.kill(old, signal.SIGKILL)
        self.eventually(lambda: self.pid("tailscaled") != old and
                        self.status()["lifecycle"] == "running")
        stopped = self.run("stop")
        assert stopped.returncode == 0, (
            stopped.stdout + stopped.stderr + self.run("diagnostics").stdout
        )
        assert self.status()["components"]["daemon"] == "stopped"

    def test_recovery_exhausts_five_attempts_and_restart_resets_budget(self):
        # Exercise the retry budget; the dedicated backoff test checks delays.
        self.runtime.set_config(self.runtime.config.replace("RESTART_BACKOFF_MAX=4", "RESTART_BACKOFF_MAX=1"))
        self.runtime.start()
        (self.root / "daemon-fail").touch()
        os.kill(self.pid("tailscaled"), signal.SIGKILL)
        self.eventually(lambda: (self.state / "run/tailscaled-recovery-failure").exists()
                        and (self.state / "run/tailscaled-recovery-failure").read_text() == "exhausted\n",
                        timeout=35)
        assert len((self.root / "starts").read_text().splitlines()) == 6
        assert self.status()["lifecycle"] == "failed"
        assert "recovery-exhausted" in [d["code"] for d in self.status()["diagnostics"]]
        starts = (self.root / "starts").read_text()
        time.sleep(1.2)
        assert starts == (self.root / "starts").read_text()
        (self.root / "daemon-fail").unlink()
        assert self.run("restart").returncode == 0
        assert self.status()["components"]["daemon"] == "running"
        assert not (self.state / "run/tailscaled-recovery-failure").exists()

    def test_stop_interrupts_recovery_backoff(self):
        self.runtime.start()
        (self.root / "daemon-fail").touch()
        os.kill(self.pid("tailscaled"), signal.SIGKILL)
        self.eventually(lambda: (self.state / "run/tailscaled-recovery-failure").exists())
        assert self.run("stop").returncode == 0
        starts = (self.root / "starts").read_text()
        time.sleep(1.2)
        assert starts == (self.root / "starts").read_text()
        assert self.status()["components"]["daemon"] == "stopped"

    def test_delayed_flag_callback_cannot_undo_explicit_stop(self):
        self.runtime.start()
        assert self.run("disable").returncode == 0
        assert self.run("enable").returncode == 0
        assert self.run("stop").returncode == 0
        assert self.run("module-event").returncode == 0
        assert self.status()["components"]["daemon"] == "stopped"

    def test_android_crash_recovery_prepares_netfilter_before_native_tun(self):
        (self.root / "android-runtime").touch()
        self.runtime.start()
        original = self.pid("tailscaled")
        os.kill(original, signal.SIGKILL)
        self.eventually(lambda: self.pid("tailscaled") != original and
                        self.status()["lifecycle"] == "running")
        import json
        modes = [json.loads(line) for line in (self.root / "daemon-modes").read_text().splitlines()]
        assert [m["tun"] for m in modes] == ["userspace-networking", "tailscale0"] * 2
        assert all(m["netfilter"] == 0 for m in modes if m["tun"] == "tailscale0")

    @pytest.mark.parametrize("stable_seconds", [299, 300])
    def test_stable_operation_resets_recovery_budget(self, stable_seconds):
        clock = self.root / "clock"
        clock.write_text("1000\n")
        script = self.runtime.scripts / "tailscale-process"
        # Control elapsed time without changing the production stability threshold.
        replace_once(script,
            "load_config || exit 1",
            'monotonic() { IFS= read -r now < "$FIXTURE_ROOT/clock"; }\n'
            "load_config || exit 1",
        )
        replace_once(script, '"$failures" -ge 5', '"$failures" -ge 1')
        self.runtime.set_config(self.runtime.config.replace("WEB_AUTOSTART=true", "WEB_AUTOSTART=false"))
        self.runtime.start()
        old = self.pid("tailscaled")
        os.kill(old, signal.SIGKILL)
        # Wait for the parent to finish recovery before advancing its clock.
        self.eventually(lambda: self.pid("tailscaled") != old and
                        (self.state / "run/lifecycle").read_text() == "running\n" and
                        self.status()["lifecycle"] == "running")
        clock.write_text(f"{1000 + stable_seconds}\n")
        old = self.pid("tailscaled")
        os.kill(old, signal.SIGKILL)
        if stable_seconds < 300:
            self.eventually(lambda: (self.state / "run/tailscaled-recovery-failure").read_text()
                            == "exhausted\n")
            assert self.status()["lifecycle"] == "failed"
            assert len((self.root / "starts").read_text().splitlines()) == 2
        else:
            self.eventually(lambda: self.pid("tailscaled") != old and
                            self.status()["lifecycle"] == "running")
            assert len((self.root / "starts").read_text().splitlines()) == 3

    def test_uninstall_stops_inotifyd_removes_owned_hook_and_preserves_identity(self):
        self.runtime.start()
        service_dir = self.root / "service.d"
        service_dir.mkdir()
        hook = service_dir / "tailscale-ksu.sh"
        shutil.copy(ROOT / "scripts/service-entry.sh", hook)
        uninstall = self.mod / "uninstall.sh"
        shutil.copy(ROOT / "uninstall.sh", uninstall)
        identity = self.state / "tailscaled.state"
        original = identity.read_bytes()
        env = dict(self.runtime.env, KST_SERVICE_DIR=str(service_dir))
        result = subprocess.run(["sh", str(uninstall)], env=env, capture_output=True,
                                text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not hook.exists()
        assert self.status()["components"]["inotifyd"] == "stopped"
        assert self.status()["components"]["daemon"] == "stopped"
        assert original == identity.read_bytes()

    @pytest.mark.skipif(not shutil.which("mksh"), reason="Android mksh required")
    def test_mksh_recovers_child_and_stops_during_blocked_wait(self):
        self.runtime.env["KST_SHELL"] = shutil.which("mksh")
        self.runtime.start()
        old = self.pid("tailscaled")
        os.kill(old, signal.SIGKILL)
        self.eventually(lambda: self.pid("tailscaled") != old and
                        self.status()["lifecycle"] == "running")
        started = time.monotonic()
        assert self.run("stop").returncode == 0
        assert time.monotonic() - started < 5
        assert self.status()["components"]["daemon"] == "stopped"

    @pytest.mark.parametrize(("record", "interface"), [
        (None, None),
        ("", None),
        ("previous-tun\n", "previous-tun"),
        ("tailscale0\nforeign0\n", None),
        ("tailscale0;id\n", None),
    ], ids=["absent", "empty", "recorded-interface", "multiple-lines", "invalid-interface"])
    def test_userspace_route_cleanup_requires_a_valid_ownership_record(self, record, interface):
        marker = self.state / "run/userspace-route"
        if record is not None:
            marker.write_text(record)
        result = self.runtime.common("TUN_NAME=changed; with_control_lock remove_userspace_route")
        assert result.returncode == 0, result.stderr
        calls = self.root / "ip-calls"
        if interface is None:
            assert not calls.exists()
        else:
            assert calls.read_text().splitlines() == [
                f"route del 100.64.0.0/10 dev {interface} metric 5",
            ]
        assert not marker.exists()

    def test_userspace_helper_exit_recovers_only_owned_route(self):
        shutil.copy(ROOT / "tests/runtime/fake_runtime.py",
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
            assert changes == [
                "route add 100.64.0.0/10 dev tailscale0 metric 5",
                "route del 100.64.0.0/10 dev tailscale0 metric 5",
                "route add 100.64.0.0/10 dev tailscale0 metric 5",
            ]

    def test_install_update_marker_triggers_finalization_without_timer(self):
        controller = self.mod / "control.sh"
        replace_once(controller,
            'exec "$KST_SHELL"',
            'if [ "$1" = install-finalize ]; then echo finalize >> "$FIXTURE_ROOT/finalized"; exit 0; fi\nexec "$KST_SHELL"')
        self.runtime.start()
        (self.mod / "update").touch()
        self.eventually(lambda: (self.root / "finalized").exists())
        (self.mod / "update").unlink()
        time.sleep(0.3)
        assert (self.root / "finalized").read_text().splitlines() == ["finalize"]

    def test_rapid_flags_finish_in_current_enabled_state(self):
        self.runtime.start()
        for _ in range(8):
            (self.mod / "disable").touch()
            (self.mod / "disable").unlink()
        self.eventually(lambda: self.status()["lifecycle"] == "running")
        daemon = self.pid("tailscaled")
        parent = self.pid("tailscaled-parent")
        assert [str(daemon)] == Path(f"/proc/{parent}/task/{parent}/children").read_text().split()

    @pytest.mark.skipif(not os.environ.get("KST_TEST_INOTIFY_BUSYBOX"), reason="Real BusyBox inotifyd binary required")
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
        assert str(Path(f"/proc/{original}/exe").readlink()).endswith(" (deleted)")
        assert self.status()["components"]["inotifyd"] == "running"
        assert self.run("inotify-start").returncode == 0
        assert original == self.pid("inotifyd")
        (self.mod / "disable").touch()
        self.eventually(lambda: self.status()["components"]["daemon"] == "stopped")
        (self.mod / "disable").unlink()
        self.eventually(lambda: self.status()["components"]["daemon"] == "running")
        assert self.run("inotify-stop").returncode == 0
        assert self.status()["components"]["inotifyd"] == "stopped"

    @pytest.mark.skipif(not os.environ.get("KST_TEST_INOTIFY_BUSYBOX"), reason="Real BusyBox inotifyd binary required")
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
        replace_once(old_common,
            '[ -n "$start" ] && [ "$actual_executable" = "$executable (deleted)" ] || return 1',
            'return 1')
        assert self.run("inotify-stop").returncode != 0
        code = '''
          . "$KST_NEW_COMMON"
          . "$KST_NEW_ACTIVATION"
          kst_runtime() { "$KST_SHELL" "$1/tailscale/scripts/tailscale-service" "$2" 9>&9; }
          with_control_lock kst_stop_generation "$BUNDLE_DIR"
        '''
        env = dict(self.runtime.env,
                   KST_NEW_COMMON=str(ROOT / "tailscale/scripts/common.sh"),
                   KST_NEW_ACTIVATION=str(ROOT / "scripts/activate-runtime.sh"))
        result = subprocess.run(["sh", "-c", code], env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        for name in ["inotifyd", "tailscaled", "tailscaled-parent", "web", "web-parent"]:
            assert not (self.state / "run" / f"{name}.pid").exists(), name
