import hashlib
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "hot-finalize.sh"


@pytest.mark.skipif(not shutil.which("sh"), reason="POSIX shell required")
class TestHotFinalize:
    @pytest.fixture(autouse=True)
    def setup_finalize(self, tmp_path):
        root = tmp_path
        self.mod = root / "modules/kernelsu-tailscaled"
        self.state = root / "state"
        self.current = self.state / "releases/current"
        self.staged = root / "modules_update/kernelsu-tailscaled"
        for path in (self.mod / "webroot", self.current / "webroot", self.current / "bin", self.staged / "webroot", self.state / "run"):
            path.mkdir(parents=True, exist_ok=True)
        for directory in (self.mod, self.current, self.staged):
            (directory / "module.prop").write_text("id=kernelsu-tailscaled\nversion=2.0.4\nversionCode=20000010\ndescription=test\n")
            for name in ("control.sh", "tailscale.sh", "action.sh", "service.sh", "uninstall.sh"):
                (directory / name).write_text(name)
            (directory / "webroot/index.html").write_text("web")
        cli = self.current / "bin/tailscale"
        cli.write_text("#!/bin/sh\nexit 0\n")
        cli.chmod(0o755)
        digest = hashlib.sha256((self.current / "webroot/index.html").read_bytes()).hexdigest()
        manifest = f"{digest}  webroot/index.html\n"
        (self.current / "bundle.sha256").write_text(manifest)
        (self.staged / "bundle.sha256").write_text(manifest)
        (self.mod / "update").touch()
        (self.state / "run/wanted").write_text("1\n")
        (self.state / "run/lifecycle").write_text("running\n")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(self.state / "run/tailscaled.sock"))

        try:
            yield
        finally:
            self.sock.close()

    def run_finalize(self, shell="sh", **extra_env):
        env = os.environ | {
            "MODDIR": str(self.mod), "TS_DIR": str(self.state),
            "KST_STAGED_DIR": str(self.staged), "BUNDLE_DIR": str(self.current),
        }
        env.update(extra_env)
        return subprocess.run([shell, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=5)

    def test_matching_healthy_hot_install_clears_pending_update(self):
        assert self.run_finalize().returncode == 0
        assert not (self.mod / "update").exists()
        assert not self.staged.exists()

    def test_mismatched_manager_view_preserves_pending_update(self):
        (self.mod / "webroot/index.html").write_text("different")
        assert self.run_finalize().returncode == 0
        assert (self.mod / "update").exists()
        assert self.staged.exists()

    def test_unhealthy_runtime_preserves_pending_update(self):
        (self.state / "run/lifecycle").write_text("failed\n")
        assert self.run_finalize().returncode == 0
        assert (self.mod / "update").exists()
        assert self.staged.exists()

    def test_mismatched_cli_launcher_preserves_pending_update(self):
        (self.mod / "tailscale.sh").write_text("stale launcher")
        assert self.run_finalize().returncode == 0
        assert (self.mod / "update").exists()
        assert self.staged.exists()

    @pytest.mark.parametrize("shell", ["sh", "mksh"])
    @pytest.mark.parametrize("busybox", [False, True])
    def test_blocked_health_probe_is_bounded_and_preserves_pending_update(self, shell, busybox):
        executable = shutil.which(shell)
        busybox_path = shutil.which("busybox")
        if not executable or (busybox and not busybox_path):
            pytest.skip("Requested shell or BusyBox unavailable")
        os.mkfifo(self.state / "run/probe-block")
        (self.current / "bin/tailscale").write_text(
            '#!/bin/sh\nread -r ignored < "$TS_DIR/run/probe-block"\n')
        result = self.run_finalize(shell=executable, KST_CLI_TIMEOUT="1",
                                   KST_BUSYBOX=busybox_path if busybox else "/nonexistent/busybox")
        assert result.returncode == 0, result.stderr
        assert (self.mod / "update").exists()
        assert self.staged.exists()
