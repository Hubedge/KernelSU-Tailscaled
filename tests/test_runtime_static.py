import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def repository_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [
        ROOT / line
        for line in result.stdout.splitlines()
        if line and (ROOT / line).is_file()
    ]


def shell_sources() -> list[Path]:
    roots = [
        ROOT / "customize.sh",
        ROOT / "service.sh",
        ROOT / "action.sh",
        ROOT / "uninstall.sh",
        ROOT / "control.sh",
        ROOT / "tailscale.sh",
    ]
    roots.extend(path for path in (ROOT / "tailscale" / "scripts").glob("*") if path.suffix != '.awk')
    roots.extend((ROOT / "scripts").glob("*.sh"))
    roots.extend((ROOT / "system" / "bin").glob("*"))
    return [path for path in roots if path.is_file()]


class TestRuntimeStatic:
    def test_runtime_layout_is_complete(self) -> None:
        required = {
            "action.sh",
            "skip_mount",
            "tailscale/config/module.conf",
            "tailscale/scripts/common.sh",
            "tailscale/scripts/tailscale-daemon",
            "tailscale/scripts/tailscale-service",
            "tailscale/scripts/tailscale-process",
            "tailscale/scripts/tailscale-inotify",
            "tailscale/scripts/tailscale-inotify-handler",
            "tailscale/scripts/tailscale-tunnel",
            "tailscale/scripts/tailscale-web",
        }
        missing = sorted(name for name in required if not (ROOT / name).is_file())
        assert missing == [], f"missing runtime files: {missing}"

    def test_default_configuration_is_native_and_loopback_only(self) -> None:
        config = (ROOT / "tailscale/config/module.conf").read_text(encoding="utf-8")
        assert "MODE=native\n" in config
        assert "TUN_NAME=tailscale0\n" in config
        assert "TAILSCALE_PORT=41641\n" in config
        assert "WEB_LISTEN=127.0.0.1:8088\n" in config
        assert "SOCKS_LISTEN=127.0.0.1:1055\n" in config

    def test_shell_and_config_files_use_lf(self) -> None:
        checked_suffixes = {".sh", ".ini", ".conf", ".yaml", ".yml"}
        offenders = []
        for path in repository_files():
            if path.suffix.lower() in checked_suffixes and b"\r\n" in path.read_bytes():
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == [], f"CRLF files: {offenders}"

    def test_runtime_never_terminates_processes_by_basename(self) -> None:
        pattern = re.compile(r"\b(?:pidof|pkill|killall)\b")
        offenders = []
        for path in shell_sources():
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == [], f"broad process matching: {offenders}"

    def test_global_service_hook_paths_are_limited_to_owner(self) -> None:
        pattern = re.compile(r"/data/adb/(?:ksu/)?service\.d")
        offenders = []
        for path in shell_sources():
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == ["uninstall.sh", "tailscale/scripts/common.sh"]

    def test_runtime_does_not_depend_on_system_overlay_wrappers(self) -> None:
        pattern = re.compile(r"/system/bin/tailscale(?:d)?(?:\s|$)")
        offenders = []
        for path in shell_sources():
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == [], f"system overlay dependency: {offenders}"
