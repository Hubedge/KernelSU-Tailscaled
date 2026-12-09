import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

fcntl = pytest.importorskip("fcntl")

ROOT = Path(__file__).resolve().parents[1]
CLI = '''
import json
import os
import signal
import sys

print(json.dumps({"binary": os.path.realpath(__file__), "args": sys.argv[1:],
                  "pid": os.getpid()}), flush=True)
command = sys.argv[2] if len(sys.argv) > 2 else ""
if command == "interactive":
    print(input(), flush=True)
    print("upstream stderr", file=sys.stderr)
    sys.exit(23)
if command == "signals":
    signal.pause()
if command == "status":
    print("failed to connect to local tailscaled", file=sys.stderr)
    sys.exit(1)
'''


@pytest.fixture(params=["sh", "mksh", "busybox"])
def cli_shell(request):
    executable = shutil.which(request.param)
    if not executable:
        pytest.skip(f"{request.param} unavailable")
    return [executable] + (["ash"] if request.param == "busybox" else [])


@pytest.mark.skipif(os.name != "posix", reason="POSIX runtime leases required")
class TestCliLauncher:
    @pytest.fixture(autouse=True)
    def setup_cli(self, tmp_path, cli_shell):
        self.shell = cli_shell
        self.module = tmp_path / "module"
        self.module.mkdir()
        shutil.copyfile(ROOT / "tailscale.sh", self.module / "tailscale.sh")
        self.state = tmp_path / "state"
        (self.state / "run").mkdir(parents=True)
        self.release = self.make_release(1)
        (self.state / "current").symlink_to(self.release)
        self.env = dict(os.environ, TS_DIR=str(self.state),
                        KST_BUSYBOX="/nonexistent/busybox", KST_CLI_TIMEOUT="1")
        self.command = self.shell + [str(self.module / "tailscale.sh")]

    def make_binary(self, directory, version):
        (directory / "bin").mkdir(parents=True)
        (directory / "engine-version").write_text(version + "\n")
        binary = directory / "bin/tailscale"
        binary.write_text(f"#!{sys.executable}\n" + CLI)
        binary.chmod(0o755)
        return directory

    def make_release(self, code, version="1.106.4"):
        directory = self.state / "releases" / f"{code}-{str(code) * 64}"
        self.make_binary(directory, version)
        scripts = directory / "tailscale/scripts"
        scripts.mkdir(parents=True)
        for name in ("common.sh", "engine-lib.sh"):
            shutil.copyfile(ROOT / "tailscale/scripts" / name, scripts / name)
        return directory

    def make_engine(self, version):
        directory = self.state / "engines" / f"{version}-arm64-{'a' * 64}"
        self.make_binary(directory, version)
        (self.state / "engine-current").symlink_to(directory)
        return directory

    def run_cli(self, *arguments, **kwargs):
        return subprocess.run(self.command + list(arguments), env=self.env,
                              capture_output=True, text=True, timeout=5, **kwargs)

    def start_cli(self, command):
        return subprocess.Popen(self.command + [command], env=self.env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def test_arguments_are_forwarded_without_shell_interpretation(self):
        arguments = ["set", "--hostname=name with spaces", "", "$(touch should-not-exist)", "*"]
        result = self.run_cli(*arguments)
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)
        assert output["args"] == [f"--socket={self.state}/run/tailscaled.sock", *arguments]
        assert output["binary"] == str(self.release / "bin/tailscale")

    @pytest.mark.parametrize("version", ["1.108.0", "1.106.4", "1.104.2"])
    def test_engine_selection_matches_runtime_version_rules(self, version):
        engine = self.make_engine(version)
        result = self.run_cli("version")
        assert result.returncode == 0, result.stderr
        selected = engine if version != "1.104.2" else self.release
        assert json.loads(result.stdout)["binary"] == str(selected / "bin/tailscale")

    @pytest.mark.parametrize("argument", ["--socket", "-socket", "--socket=/other", "-socket=/other"])
    def test_socket_overrides_are_rejected_before_and_after_subcommand(self, argument):
        for arguments in ([argument, "status"], ["status", argument]):
            result = self.run_cli(*arguments)
            assert result.returncode == 2
            assert result.stdout == ""
            assert "socket overrides are not supported" in result.stderr

    def test_stopped_disabled_module_preserves_lifecycle_identity_and_configuration(self):
        (self.module / "disable").touch()
        (self.state / "run/wanted").write_text("0\n")
        (self.state / "run/lifecycle").write_text("stopped\n")
        (self.state / "tailscaled.state").write_bytes(b"private identity")
        (self.state / "config").mkdir()
        (self.state / "config/module.conf").write_text("MODE=native\n")
        before = {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        for command in ("version", "help"):
            result = self.run_cli(command)
            assert result.returncode == 0, result.stderr
        result = self.run_cli("status")
        assert result.returncode == 1
        assert "failed to connect to local tailscaled" in result.stderr
        assert (self.module / "disable").exists()
        assert before == {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()}

    @pytest.mark.parametrize("invalid", ["missing", "outside", "dangling", "regular-file", "symlink-root"])
    def test_invalid_selection_never_falls_back_to_manager_or_staged_binary(self, invalid):
        (self.state / "current").unlink()
        self.make_binary(self.module, "1.108.0")
        if invalid == "outside":
            (self.state / "current").symlink_to(self.module)
        elif invalid == "dangling":
            (self.state / "current").symlink_to(self.state / "releases/missing")
        elif invalid == "regular-file":
            (self.state / "current").write_text(str(self.release))
        elif invalid == "symlink-root":
            releases = self.state / "releases"
            outside = self.state.parent / "outside"
            releases.rename(outside)
            releases.symlink_to(outside)
            (self.state / "current").symlink_to(outside / self.release.name)
        result = self.run_cli("version")
        assert result.returncode != 0
        assert result.stdout == ""

    def test_invalid_engine_pointer_fails_without_executing_cli(self):
        (self.state / "engine-current").symlink_to(self.module)
        result = self.run_cli("version")
        assert result.returncode != 0
        assert result.stdout == ""

    def test_interactive_io_exit_code_and_independence_from_controller_lock(self):
        with (self.state / "run/control.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.run_cli("interactive", input="hello from terminal\n")
        assert result.returncode == 23
        assert result.stdout.splitlines()[1] == "hello from terminal"
        assert result.stderr == "upstream stderr\n"

    def test_launcher_exec_preserves_pid_and_signal_delivery(self):
        process = self.start_cli("signals")
        try:
            output = json.loads(process.stdout.readline())
            assert output["pid"] == process.pid
            process.send_signal(signal.SIGTERM)
            _, stderr = process.communicate(timeout=5)
            assert process.returncode == -signal.SIGTERM, stderr
        finally:
            if process.returncode is None:
                process.kill()
                process.communicate(timeout=5)

    def test_running_command_protects_old_release_and_engine_during_cleanup(self):
        engine = self.make_engine("1.108.0")
        newer = self.make_release(2, "1.110.0")
        process = self.start_cli("interactive")
        try:
            assert json.loads(process.stdout.readline())["binary"] == str(engine / "bin/tailscale")
            # Outlive the configured dashboard CLI timeout while waiting for
            # terminal input. Interactive commands must keep their leases.
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=1.2)
            (self.state / "current").unlink()
            (self.state / "current").symlink_to(newer)
            (self.state / "engine-current").unlink()
            self.cleanup(newer)
            assert self.release.exists()
            assert engine.exists()
            stdout, stderr = process.communicate("finished\n", timeout=5)
            assert process.returncode == 23, stderr
            assert stdout == "finished\n"
        finally:
            if process.returncode is None:
                process.kill()
                process.communicate(timeout=5)
        self.cleanup(newer)
        assert not self.release.exists()
        assert not engine.exists()
        assert newer.exists()

    def cleanup(self, selected):
        result = subprocess.run(self.shell + ["-c", '''
          . "$BUNDLE_DIR/tailscale/scripts/common.sh"
          . "$LIBRARY"
          with_control_lock kst_cleanup_versions
        '''], env=dict(self.env, BUNDLE_DIR=str(selected),
                       SCRIPT_DIR=str(selected / "tailscale/scripts"),
                       LIBRARY=str(ROOT / "scripts/bundle-lib.sh")),
            capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
