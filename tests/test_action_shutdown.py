import json
import os
import shutil
import subprocess

import pytest

from tests.runtime import busybox_for_runtime
from tests.runtime.harness import ROOT


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell required")
class TestActionShutdown:
    @pytest.mark.parametrize(
        ("shell", "standalone"),
        [
            pytest.param("/bin/sh", False, id="host"),
            pytest.param(
                shutil.which("mksh"),
                False,
                id="mksh",
                marks=pytest.mark.skipif(
                    not shutil.which("mksh"), reason="Android mksh required"
                ),
            ),
            pytest.param(
                (shutil.which("busybox") or "busybox") + " sh",
                True,
                id="busybox",
                marks=pytest.mark.skipif(
                    not shutil.which("busybox"),
                    reason="BusyBox standalone ash required",
                ),
            ),
        ],
    )
    def test_action_stops_runtime_and_allows_restart(self, runtime, shell, standalone):
        for name in ["action.sh", "control.sh"]:
            shutil.copyfile(ROOT / name, runtime.mod / name)
        shutil.copytree(ROOT / "scripts", runtime.bundle / "scripts")
        (runtime.state / "releases").mkdir()
        selected = runtime.state / "releases/fixture"
        runtime.bundle.rename(selected)
        runtime.bundle = selected
        runtime.bin = selected / "bin"
        runtime.scripts = selected / "tailscale/scripts"
        runtime.service = runtime.scripts / "tailscale-service"
        # Test the complete chain with the same shell for bare "sh" calls
        # and explicitly launched runtime children.
        wrapper = runtime.bin / "sh"
        wrapper.write_text("#!/bin/sh\nexec " + shell + ' "$@"\n')
        wrapper.chmod(0o755)
        runtime.env.update(
            BUNDLE_DIR=str(selected),
            KST_SHELL=str(wrapper),
            # Manager re-enable and Restart can now serialize
            # behind startup; use the production lock timeout.
            KST_LOCK_TIMEOUT="15",
            PATH=str(runtime.bin) + ":" + os.environ["PATH"],
            KST_LEGACY_DIR=str(runtime.root / "absent-legacy"),
            KST_BUSYBOX=(
                busybox_for_runtime(runtime.root / "busybox")
                if shutil.which("busybox")
                else str(runtime.root / "absent-busybox")
            ),
        )
        if standalone:
            runtime.env["ASH_STANDALONE"] = "1"
        (runtime.state / "current").symlink_to(selected)

        def run(script, *args):
            result = subprocess.run(
                [str(wrapper), str(runtime.mod / script), *args],
                env=runtime.env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            return result

        run("control.sh", "start")
        stopped = run("action.sh")
        assert "Tailscale runtime stopped" in stopped.stdout
        assert (runtime.mod / "disable").exists()
        status = json.loads(run("control.sh", "status-json").stdout)
        assert status["lifecycle"] == "disabled"
        assert status["components"]["inotifyd"] == "running"
        assert all(
            status["components"][key] == "stopped"
            for key in ["daemon", "web", "dataPlane"]
        )
        # Manager re-enable can start the runtime before WebUI Restart.
        (runtime.mod / "disable").unlink()
        run("control.sh", "restart")
        status = json.loads(run("control.sh", "status-json").stdout)
        assert status["components"]["daemon"] == "running"
        run("control.sh", "stop")
