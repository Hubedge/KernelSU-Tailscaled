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

    def test_common_helpers_validate_owned_processes(self) -> None:
        source = (ROOT / "tailscale/scripts/common.sh").read_text(encoding="utf-8")
        for function in (
            "log()",
            "read_pid()",
            "pid_matches()",
            "stop_owned()",
            "socket_ready()",
            "tcp_ready()",
            "load_config()",
            "module_disabled()",
        ):
            assert function in source
        assert "/proc/$pid/cmdline" in source
        assert "eval " not in source

    def test_service_command_surface_is_fixed(self) -> None:
        source = (ROOT / "tailscale/scripts/tailscale-service").read_text(
            encoding="utf-8"
        )
        for command in (
            "enable)",
            "disable)",
            "toggle)",
            "start)",
            "stop)",
            "restart)",
            "status)",
            "status-json)",
            "logs)",
            "web-restart)",
        ):
            assert command in source
        assert "eval " not in source

    def test_action_button_delegates_to_toggle(self) -> None:
        source = (ROOT / "action.sh").read_text(encoding="utf-8")
        assert 'MODDIR=${0%/*}' in source
        assert '"$MODDIR/control.sh" toggle' in source

    def test_boot_service_respects_disable_marker(self) -> None:
        source = (ROOT / "service.sh").read_text(encoding="utf-8")
        assert 'MODDIR=${0%/*}' in source
        assert '"$MODDIR/disable"' in source
        assert '"$MODDIR/control.sh" boot' in source

    def test_installer_validates_bundle_and_delegates_complete_install(self) -> None:
        source = (ROOT / "customize.sh").read_text(encoding="utf-8")
        assert '"$MODPATH/bin/tailscale"' in source
        assert '"$MODPATH/bin/tailscaled"' in source
        assert '"$MODPATH/bundle.sha256"' in source
        assert 'kst_verify_bundle "$MODPATH"' in source
        assert 'scripts/install-runtime.sh' in source
        assert '/data/adb/tailscale' not in source
        assert '> "$STATE_FILE"' not in source
        assert 'rm -rf "$TS_DIR"' not in source

    def test_official_web_is_bound_to_loopback(self) -> None:
        source = (ROOT / "tailscale/scripts/tailscale-web").read_text(encoding="utf-8")
        assert 'web --listen="$WEB_LISTEN"' in source
        assert 'WEB_LISTEN=127.0.0.1:8088' in (ROOT / "tailscale/config/module.conf").read_text(encoding="utf-8")

    def test_control_proxy_is_explicit_and_optional(self) -> None:
        config = (ROOT / "tailscale/config/module.conf").read_text(encoding="utf-8")
        daemon = (ROOT / "tailscale/scripts/tailscale-daemon").read_text(encoding="utf-8")
        assert "CONTROL_PROXY=\n" in config
        assert 'HTTPS_PROXY="$CONTROL_PROXY"' in daemon
        assert 'NO_PROXY="127.0.0.1,localhost"' in daemon

    def test_fresh_hostname_prefers_device_name_and_preserves_existing_state(self) -> None:
        config = (ROOT / "tailscale/config/module.conf").read_text(encoding="utf-8")
        daemon = (ROOT / "tailscale/scripts/tailscale-daemon").read_text(encoding="utf-8")
        assert "DEVICE_HOSTNAME=\n" in config
        assert 'HOSTNAME_MARKER="$TS_DIR/hostname.initialized"' in daemon
        assert "initialize_hostname()" in daemon
        assert "getprop ro.product.name" in daemon
        assert 'set --hostname="$hostname"' in daemon
        assert 'settings get global device_name' in daemon
        assert '[ -f "$FRESH_MARKER" ] || return 0' in daemon
        assert '--accept-dns=false --accept-routes=false' in daemon

    def test_legacy_runtime_files_are_removed(self) -> None:
        legacy = {
            "tailscale/settings.ini",
            "tailscale/scripts/start.sh",
            "tailscale/scripts/tailscaled.inotify",
            "tailscale/scripts/tailscaled.service",
            "tailscale/scripts/tailscaled.tun",
            "tailscale/scripts/tailscaled.tun.down",
            "tailscale/scripts/tailscaled.tun.up",
            "system/bin/tailscaled.tun",
        }
        present = sorted(name for name in legacy if (ROOT / name).exists())
        assert present == [], f"legacy runtime files: {present}"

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

    def test_global_service_hook_is_owned_and_removed_on_uninstall(self) -> None:
        pattern = re.compile(r"/data/adb/(?:ksu/)?service\.d")
        offenders = []
        for path in shell_sources():
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == ["uninstall.sh", "tailscale/scripts/common.sh"]
        assert (
            'KernelSU-Tailscaled owned general boot script.'
            in (ROOT / 'scripts/service-entry.sh').read_text()
        )
        assert 'rm -f "$hook"' in (ROOT / 'uninstall.sh').read_text()

    def test_runtime_does_not_depend_on_system_overlay_wrappers(self) -> None:
        pattern = re.compile(r"/system/bin/tailscale(?:d)?(?:\s|$)")
        offenders = []
        for path in shell_sources():
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(path.relative_to(ROOT).as_posix())
        assert offenders == [], f"system overlay dependency: {offenders}"
