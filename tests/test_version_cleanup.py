import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.runtime import busybox_for_runtime

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory leases required")
class TestVersionCleanup:
    @pytest.fixture(autouse=True)
    def setup_versions(self, tmp_path):
        self.state = tmp_path / "state"
        self.bundle = tmp_path / "bundle"
        self.bundle.mkdir()
        (self.bundle / "tailscale/scripts").mkdir(parents=True)
        shutil.copyfile(ROOT / "tailscale/scripts/engine-lib.sh",
                        self.bundle / "tailscale/scripts/engine-lib.sh")
        (self.bundle / "engine-version").write_text("1.104.2\n")
        self.env = dict(os.environ, TS_DIR=str(self.state), BUNDLE_DIR=str(self.bundle))
        (self.state / "run").mkdir(parents=True)
        self.releases = [self.version("releases", f"{code}-" + str(code) * 64)
                         for code in range(1, 5)]
        self.engines = [self.version("engines", f"1.10{code}.0-arm64-" + str(code) * 64)
                        for code in range(5, 9)]

    def version(self, root, name):
        path = self.state / root / name
        (path / "bin").mkdir(parents=True)
        (path / "bin/tailscale").write_text("payload")
        (path / "engine-version").write_text("1.106.0\n")
        if root == "releases":
            (path / "tailscale/scripts").mkdir(parents=True)
            (path / "tailscale/scripts/common.sh").write_text("runtime_leases() {\n  :\n}\n")
        return path

    def pointer(self, name, target):
        (self.state / name).symlink_to(target)

    def script(self, body):
        return f'''
          . "{ROOT / 'tailscale/scripts/common.sh'}"
          . "{ROOT / 'scripts/bundle-lib.sh'}"
          {body}
        '''

    def cleanup(self, setup=""):
        # Exercise invalid selection metadata directly: normal common.sh startup
        # rejects an invalid engine-current before dispatch reaches cleanup.
        result = subprocess.run(
            ["sh", "-c", f'''
              . "{ROOT / 'scripts/bundle-lib.sh'}"
              flock_command() {{ command flock "$@"; }}
              exec 9>"$TS_DIR/run/control.lock"
              flock -x 9
              {setup}
              kst_cleanup_versions
            '''],
            env=self.env, capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        return result

    def test_only_current_previous_and_staged_versions_are_retained(self):
        for pointer, target in zip(
            ("current", "previous", "engine-current", "engine-ready"),
            (self.releases[0], self.releases[1], self.engines[0], self.engines[1]),
        ):
            self.pointer(pointer, target)
        identity = self.state / "tailscaled.state"
        identity.write_bytes(b"private identity")
        result = self.cleanup()
        assert result.stderr == ""
        assert [path.exists() for path in self.releases] == [True, True, False, False]
        assert [path.exists() for path in self.engines] == [True, True, False, False]
        assert identity.read_bytes() == b"private identity"

    def test_caller_bundle_is_retained_even_without_a_pointer(self):
        caller = self.releases[-1]
        shutil.copytree(self.bundle, caller, dirs_exist_ok=True)
        self.env["BUNDLE_DIR"] = str(caller)
        self.cleanup()
        assert caller.exists()
        assert not any(path.exists() for path in self.releases[:-1])

    @pytest.mark.parametrize("journal", ["directory", "file", "dangling-symlink"])
    def test_pending_transaction_defers_all_cleanup(self, journal):
        path = self.state / "engine-transaction"
        if journal == "directory":
            path.mkdir()
        elif journal == "file":
            path.touch()
        else:
            path.symlink_to(self.state / "missing-journal")
        self.cleanup()
        assert all(path.exists() for path in self.releases + self.engines)
        if journal == "directory":
            path.rmdir()
        else:
            path.unlink()
        self.cleanup()
        assert not any(path.exists() for path in self.releases + self.engines)

    @pytest.mark.parametrize("pointer", ["current", "previous", "engine-current", "engine-ready"])
    @pytest.mark.parametrize("invalid", ["dangling", "outside", "regular-file"])
    def test_invalid_pointer_defers_both_roots_and_reports_failure(self, pointer, invalid):
        path = self.state / pointer
        if invalid == "regular-file":
            path.write_text("invalid pointer")
        else:
            path.symlink_to(self.bundle if invalid == "outside" else self.state / "missing")
        result = self.cleanup()
        assert "Version cleanup failed" in result.stderr
        assert all(path.exists() for path in self.releases + self.engines)

    @pytest.mark.parametrize("root", ["releases", "engines"])
    def test_symlink_root_is_preserved_and_blocks_all_deletions(self, root):
        original = self.state / root
        outside = self.state.parent / root
        original.rename(outside)
        original.symlink_to(outside)
        result = self.cleanup()
        assert "Version cleanup failed" in result.stderr
        assert all(path.exists() for path in self.releases + self.engines)
        assert original.is_symlink()

    def test_staging_unknown_directories_and_symlink_entries_are_preserved(self):
        extras = []
        for root, temporary in [("releases", ".prepare.fixture"), ("engines", ".download.fixture")]:
            for name in [temporary, "unknown"]:
                path = self.state / root / name
                path.mkdir()
                extras.append(path)
            name = ("9-" if root == "releases" else "1.109.0-arm64-") + "f" * 64
            link = self.state / root / name
            link.symlink_to(self.bundle)
            extras.append(link)
        (self.releases[0] / "external").symlink_to(self.bundle)
        self.cleanup()
        assert all(path.exists() for path in extras)
        assert (self.bundle / "engine-version").is_file()
        assert not any(path.exists() for path in self.releases + self.engines)

    def test_partial_deletion_failure_is_reported_and_can_be_retried(self):
        result = self.cleanup('''
          rm() { command rm -f "$2/engine-version"; return 1; }
        ''')
        assert "Version cleanup failed" in result.stderr
        assert all(path.is_dir() for path in self.releases + self.engines)
        assert not any((path / "engine-version").exists() for path in self.releases + self.engines)
        self.cleanup()
        assert not any(path.exists() for path in self.releases + self.engines)

    @pytest.mark.parametrize("reference", ["bundle", "engine", "cwd"])
    def test_pre_lease_readers_are_retained_until_exit(self, reference):
        caller = self.releases[-1]
        shutil.copytree(self.bundle, caller, dirs_exist_ok=True)
        # Retain the old selection preamble without leases. Keep this fixture
        # self-contained so shallow CI checkouts need no historical Git object.
        (caller / "tailscale/scripts/common.sh").write_text(
            '. "$BUNDLE_DIR/tailscale/scripts/engine-lib.sh"\n'
            'engine_select || exit 1\n')
        self.pointer("engine-current", self.engines[0])
        protected = self.engines[0] if reference == "engine" else caller
        env = dict(self.env, BUNDLE_DIR=str(caller))
        if reference == "cwd":
            command = ["sh", "-c", 'echo ready; read -r finished; cat engine-version']
            env = self.env
        else:
            command = ["sh", "-c", '''
              . "$BUNDLE_DIR/tailscale/scripts/common.sh"
              echo ready
              read -r finished
              cat "$ENGINE_DIR/engine-version"
            ''' if reference == "engine" else '''
              . "$BUNDLE_DIR/tailscale/scripts/common.sh"
              echo ready
              read -r finished
              cat "$BUNDLE_DIR/engine-version"
            ''']
        process = subprocess.Popen(command, cwd=caller if reference == "cwd" else ROOT,
                                   env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        try:
            assert process.stdout.readline() == "ready\n"
            (self.state / "engine-current").unlink()
            result = self.cleanup()
            assert result.stderr == ""
            assert protected.exists()
            assert all(path.exists() for path in self.releases + self.engines)
        finally:
            stdout, stderr = process.communicate("done\n", timeout=5)
        assert process.returncode == 0, stderr
        assert stdout.strip() in ("1.104.2", "1.106.0")
        marker = self.state / "run/version-cleanup-adoption-boot"
        boot = Path("/proc/sys/kernel/random/boot_id").read_text()
        assert marker.read_text() == boot
        self.cleanup()
        assert marker.read_text() == boot
        assert protected.exists()
        # Model a subsequent boot only after the pre-lease reader has exited.
        marker.write_text("00000000-0000-0000-0000-000000000000\n")
        self.cleanup()
        assert not protected.exists()
        assert marker.read_text() == "00000000-0000-0000-0000-000000000000\n"

    @pytest.mark.parametrize("failure", ["write", "publish", "invalid-marker", "symlink-marker", "boot-id"])
    def test_adoption_metadata_failure_preserves_all_versions(self, failure):
        (self.releases[0] / "tailscale/scripts/common.sh").write_text("# pre-lease runtime\n")
        marker = self.state / "run/version-cleanup-adoption-boot"
        setup = ""
        if failure == "write":
            setup = 'mktemp() { return 1; }'
        elif failure == "publish":
            setup = 'mv() { return 1; }'
        elif failure == "invalid-marker":
            marker.write_text("invalid")
        elif failure == "symlink-marker":
            marker.symlink_to(self.bundle / "engine-version")
        else:
            setup = 'cat() { case "$1" in /proc/sys/kernel/random/boot_id) return 1 ;; *) command cat "$@" ;; esac; }'
        result = self.cleanup(setup)
        assert "Version cleanup failed" in result.stderr
        assert all(path.exists() for path in self.releases + self.engines)
        if failure in ("write", "publish", "boot-id"):
            assert not marker.exists()
            assert not list((self.state / "run").glob(".cleanup-adoption.*"))
            assert self.cleanup().stderr == ""
            assert marker.read_text() == Path("/proc/sys/kernel/random/boot_id").read_text()
            assert all(path.exists() for path in self.releases + self.engines)

    def test_cleanup_waits_for_selection_under_the_control_lock(self):
        selector = subprocess.Popen(
            ["sh", "-c", self.script('''
              select_version() {
                echo ready
                read -r finished
                kst_pointer current "$1"
              }
              with_control_lock select_version "$1"
            '''), "selector", str(self.releases[0])],
            env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
        cleaner = None
        try:
            assert selector.stdout.readline() == "ready\n"
            cleaner = subprocess.Popen(
                ["sh", "-c", self.script('''
                  echo waiting
                  with_control_lock kst_cleanup_versions
                ''')],
                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            assert cleaner.stdout.readline() == "waiting\n"
            _, stderr = selector.communicate("done\n", timeout=5)
            assert selector.returncode == 0, stderr
            _, stderr = cleaner.communicate(timeout=5)
            assert cleaner.returncode == 0, stderr
            assert self.releases[0].exists()
            assert not any(path.exists() for path in self.releases[1:] + self.engines)
        finally:
            for process in (selector, cleaner):
                if process is not None and process.returncode is None:
                    process.kill()
                    process.communicate(timeout=5)

    @pytest.mark.parametrize("shell", ["sh", "mksh", "busybox"])
    @pytest.mark.parametrize("busybox_flock", [False, True])
    @pytest.mark.parametrize("probe", [False, True], ids=["exec", "bounded"])
    def test_active_bundle_and_engine_leases_defer_cleanup_until_exit(self, shell, busybox_flock, probe):
        executable = shutil.which(shell)
        busybox = shutil.which("busybox")
        if not executable or (busybox_flock and not busybox):
            pytest.skip("Requested shell or BusyBox unavailable")
        busybox_command = busybox
        if busybox_flock:
            applets = subprocess.run([busybox, "--list"], capture_output=True, text=True, check=True)
            if "flock" not in applets.stdout.splitlines():
                busybox_command = busybox_for_runtime(self.state.parent / "busybox")
        caller = self.releases[-1]
        shutil.copytree(self.bundle, caller, dirs_exist_ok=True)
        self.pointer("engine-current", self.engines[0])
        env = dict(self.env, BUNDLE_DIR=str(caller),
                   KST_BUSYBOX=busybox_command if busybox_flock else "/nonexistent/busybox")
        command = [executable] + (["ash"] if shell == "busybox" else [])
        # Android mksh needs explicit FD inheritance when executing a child.
        body = ('bounded 2 sh -c \'echo ready; read -r finished\'' if probe else
                'exec sh -c \'echo ready; read -r finished\' 6>&6 5>&5')
        process = subprocess.Popen(
            command + ["-c", self.script(body)],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert process.stdout.readline() == "ready\n"
            (self.state / "engine-current").unlink()
            self.cleanup()
            assert caller.exists()
            assert self.engines[0].exists()
            assert not any(path.exists() for path in self.releases[:-1] + self.engines[1:])
        finally:
            _, stderr = process.communicate("done\n", timeout=5)
        assert process.returncode == 0, stderr
        if probe and busybox_flock:
            # BusyBox's detached timeout watchdog holds inherited descriptors
            # until its deadline. Wait on the lease itself rather than polling.
            subprocess.run(["flock", "-x", "-w", "5", str(caller), "true"],
                           check=True, timeout=6)
        self.cleanup()
        assert not caller.exists()
        assert not self.engines[0].exists()
