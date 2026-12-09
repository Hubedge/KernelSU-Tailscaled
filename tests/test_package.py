import hashlib
import struct
import subprocess
import sys
import warnings
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify-package.py"


def with_manifest(entries: dict[str, bytes]) -> dict[str, bytes]:
    result = dict(entries)
    lines = []
    for name in sorted(path for path in entries if path.startswith("files/")):
        digest = hashlib.sha256(entries[name]).hexdigest()
        lines.append(f"{digest}  {name}")
    result["files/manifest.sha256"] = ("\n".join(lines) + "\n").encode()
    return result


def with_bundles(entries: dict[str, bytes]) -> dict[str, bytes]:
    result = {
        name: data
        for name, data in entries.items()
        if not name.startswith("files/bundle-") and name != "files/manifest.sha256"
    }
    for arch in ("arm", "arm64"):
        if f"files/tailscale-{arch}" not in result:
            continue
        installed = {
            name: data
            for name, data in result.items()
            if not name.startswith(("META-INF/", "files/")) and name != "customize.sh"
        }
        installed["engine-version"] = result["files/VERSION.txt"]
        for binary in ("tailscale", "tailscaled"):
            installed[f"bin/{binary}"] = result[f"files/{binary}-{arch}"]
        result[f"files/bundle-{arch}.sha256"] = "".join(
            f"{hashlib.sha256(installed[name]).hexdigest()}  {name}\n"
            for name in sorted(installed)
        ).encode()
    return with_manifest(result)


def good_entries() -> dict[str, bytes]:
    return with_bundles(
        {
            "LICENSE": b"test license\n",
            "NOTICE": b"test notice\n",
            "THIRD_PARTY_LICENSES.txt": b"test third-party licenses\n",
            "module.prop": (
                b"id=tailscale-ksu\n"
                b"name=Tailscale for KSU\n"
                b"version=1.102.3.1\n"
                b"versionCode=011020301\n"
                b"author=test\n"
                b"description=test fixture\n"
            ),
            "module.json": b'{"metamodule":false,"sourceUrl":"https://github.com/Hubedge/Tailscale-KSU"}\n',
            "control.sh": b"#!/system/bin/sh\nexit 0\n",
            "tailscale.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/bundle-lib.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/runtime-control.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/install-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/activate-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/migrate-legacy.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/status-summary.sh": b"#!/system/bin/sh\nexit 0\n",
            "scripts/hot-finalize.sh": b"#!/system/bin/sh\nexit 0\n",
            "customize.sh": b"#!/system/bin/sh\nexit 0\n",
            "META-INF/com/google/android/update-binary": b"#!/system/bin/sh\nexit 0\n",
            "META-INF/com/google/android/updater-script": b"#MAGISK\n",
            "service.sh": b"#!/system/bin/sh\nexit 0\n",
            "uninstall.sh": b"#!/system/bin/sh\nexit 0\n",
            "webroot/index.html": b"<!doctype html><title>Tailscale</title>\n",
            "webroot/licenses/Apache-2.0.txt": b"Apache License 2.0 fixture\n",
            "webroot/licenses/Lucide.txt": b"Lucide license fixture\n",
            "tailscale/config/module.conf": b"MODE=native\n",
            "tailscale/scripts/tailscale-service": b"#!/system/bin/sh\nexit 0\n",
            "files/tailscale-arm": b"arm-cli",
            "files/tailscaled-arm": b"arm-daemon",
            "files/tailscale-arm64": b"arm64-cli",
            "files/tailscaled-arm64": b"arm64-daemon",
            "files/VERSION.txt": b"v1.102.3\n",
        }
    )


def write_zip(path: Path, entries: dict[str, bytes]) -> None:
    executable = {
        "customize.sh",
        "META-INF/com/google/android/update-binary",
        "service.sh",
        "uninstall.sh",
        "tailscale/scripts/tailscale-service",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            mode = (
                0o755
                if name in executable
                or name in {"control.sh", "tailscale.sh"}
                or name.startswith("scripts/")
                or name.startswith("files/tailscale")
                else 0o644
            )
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, content)


def entries_for_arch(arch: str) -> dict[str, bytes]:
    entries = good_entries()
    other = "arm64" if arch == "arm" else "arm"
    entries.pop(f"files/tailscale-{other}")
    entries.pop(f"files/tailscaled-{other}")
    entries.pop("files/manifest.sha256")
    return with_bundles(entries)


class TestPackageVerifier:
    @pytest.fixture(autouse=True)
    def package_path(self, tmp_path):
        self.root = tmp_path

    def run_verifier(
        self, archive: Path, arch: str = "all"
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VERIFIER), "--zip", str(archive), "--arch", arch],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )

    def test_accepts_valid_full_package(self) -> None:
        archive = self.root / "module.zip"
        write_zip(archive, good_entries())

        result = self.run_verifier(archive)

        assert result.returncode == 0, result.stderr
        assert result.stdout == f"OK: {archive} (all)\n"

    def test_rejects_oversized_archive(self) -> None:
        archive = self.root / "module.zip"
        write_zip(archive, good_entries())
        with archive.open("r+b") as output:
            output.truncate(100 * 1024 * 1024 + 1)

        result = self.run_verifier(archive)

        assert result.returncode != 0
        assert "ZIP exceeds 100 MiB" in result.stderr

    def test_rejects_excessive_entry_count(self) -> None:
        archive = self.root / "module.zip"
        entries = good_entries()
        entries.update({f"extra/{index}": b"" for index in range(20_001 - len(entries))})
        write_zip(archive, entries)

        result = self.run_verifier(archive)

        assert result.returncode != 0
        assert "ZIP exceeds entry or uncompressed size limits" in result.stderr

    @pytest.mark.parametrize(
        ("uncompressed_size", "error"),
        [
            (512 * 1024 * 1024 + 1, "ZIP exceeds entry or uncompressed size limits"),
            (1024 * 1024, "ZIP exceeds compression ratio limit"),
        ],
    )
    def test_rejects_excessive_expansion_before_reading_payloads(
        self, uncompressed_size: int, error: str
    ) -> None:
        archive = self.root / "module.zip"
        write_zip(archive, good_entries())
        data = bytearray(archive.read_bytes())
        # ZIP central-directory headers declare the sizes used before extraction.
        header = data.index(b"PK\x01\x02")
        struct.pack_into("<I", data, header + 24, uncompressed_size)
        archive.write_bytes(data)

        result = self.run_verifier(archive)

        assert result.returncode != 0
        assert error in result.stderr

    def assert_rejected(
        self,
        entries: dict[str, bytes],
        expected_error: str,
        arch: str = "all",
    ) -> None:
        archive = self.root / "module.zip"
        write_zip(archive, entries)

        result = self.run_verifier(archive, arch)

        assert result.returncode != 0, result.stdout
        assert expected_error in result.stderr

    def test_rejects_parent_path(self) -> None:
        entries = good_entries()
        entries["../escape"] = b"bad"
        self.assert_rejected(entries, "unsafe ZIP path")

    def test_rejects_backslash_path(self) -> None:
        archive_path = self.root / "module.zip"
        entries = good_entries()
        entries["webroot/escape.js"] = b"bad"
        write_zip(archive_path, entries)
        raw = archive_path.read_bytes().replace(
            b"webroot/escape.js", b"webroot\\escape.js"
        )
        archive_path.write_bytes(raw)

        result = self.run_verifier(archive_path)

        assert result.returncode != 0, result.stdout
        assert "unsafe ZIP path" in result.stderr

    def test_rejects_duplicate_entry(self) -> None:
        archive_path = self.root / "module.zip"
        write_zip(archive_path, good_entries())
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(archive_path, "a") as archive:
                archive.writestr("module.prop", b"id=other\n")

        result = self.run_verifier(archive_path)

        assert result.returncode != 0, result.stdout
        assert "duplicate ZIP entry" in result.stderr

    def test_rejects_missing_module_metadata(self) -> None:
        entries = good_entries()
        entries.pop("module.prop")
        self.assert_rejected(entries, "missing required entry: module.prop")

    def test_rejects_missing_installer_entrypoint(self) -> None:
        entries = good_entries()
        entries.pop("META-INF/com/google/android/update-binary")
        self.assert_rejected(
            entries,
            "missing required entry: META-INF/com/google/android/update-binary",
        )

    def test_rejects_invalid_module_id(self) -> None:
        entries = good_entries()
        entries["module.prop"] = entries["module.prop"].replace(
            b"id=tailscale-ksu", b"id=wrong-module"
        )
        self.assert_rejected(entries, "unexpected module id")

    @pytest.mark.parametrize("source", [None, "https://github.com/WayneShao/KernelSU-Tailscaled"])
    def test_rejects_missing_or_wrong_source_repository(self, source: str | None) -> None:
        entries = good_entries()
        entries["module.json"] = (
            b'{"metamodule":false}\n'
            if source is None
            else f'{{"metamodule":false,"sourceUrl":"{source}"}}\n'.encode()
        )
        self.assert_rejected(with_bundles(entries), "sourceUrl must identify this source repository")

    def test_rejects_missing_webui_entry(self) -> None:
        entries = good_entries()
        entries.pop("webroot/index.html")
        self.assert_rejected(entries, "missing required entry: webroot/index.html")

    def test_rejects_missing_webui_license(self) -> None:
        entries = good_entries()
        entries.pop("webroot/licenses/Lucide.txt")
        self.assert_rejected(
            entries, "missing required entry: webroot/licenses/Lucide.txt"
        )

    @pytest.mark.parametrize("name", ["LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt"])
    def test_rejects_missing_license_notice(self, name: str) -> None:
        entries = good_entries()
        entries.pop(name)
        self.assert_rejected(entries, f"missing required entry: {name}")

    def test_rejects_crlf_shell_script(self) -> None:
        entries = good_entries()
        entries["service.sh"] = b"#!/system/bin/sh\r\nexit 0\r\n"
        self.assert_rejected(entries, "CRLF text file: service.sh")

    def test_rejects_non_executable_shell_script(self) -> None:
        entries = good_entries()
        archive_path = self.root / "module.zip"
        write_zip(archive_path, entries)
        rewritten = self.root / "rewritten.zip"
        with (
            zipfile.ZipFile(archive_path) as source,
            zipfile.ZipFile(rewritten, "w") as target,
        ):
            for source_info in source.infolist():
                info = zipfile.ZipInfo(source_info.filename)
                info.create_system = 3
                mode = (
                    0o644
                    if source_info.filename == "service.sh"
                    else (source_info.external_attr >> 16) & 0o7777
                )
                info.external_attr = (0o100000 | mode) << 16
                target.writestr(info, source.read(source_info))

        result = self.run_verifier(rewritten)

        assert result.returncode != 0, result.stdout
        assert "entry is not executable: service.sh" in result.stderr

    def test_rejects_missing_manifest(self) -> None:
        entries = good_entries()
        entries.pop("files/manifest.sha256")
        self.assert_rejected(entries, "missing required entry: files/manifest.sha256")

    def test_rejects_manifest_hash_mismatch(self) -> None:
        entries = good_entries()
        entries["files/tailscale-arm64"] = b"modified"
        self.assert_rejected(entries, "SHA-256 mismatch: files/tailscale-arm64")

    def test_rejects_changed_installed_script(self) -> None:
        entries = good_entries()
        entries["control.sh"] += b"# changed\n"
        self.assert_rejected(entries, "installed bundle manifest mismatch: arm")

    def test_rejects_missing_engine_version(self) -> None:
        entries = good_entries()
        entries.pop("files/VERSION.txt")
        self.assert_rejected(entries, "missing required entry: files/VERSION.txt")

    def test_rejects_dot_path(self) -> None:
        entries = good_entries()
        entries["."] = b"bad"
        self.assert_rejected(entries, "unsafe ZIP path")

    def test_rejects_full_package_missing_architecture(self) -> None:
        self.assert_rejected(
            entries_for_arch("arm64"),
            "missing architecture payload: arm",
        )

    def test_accepts_matching_architecture_package(self) -> None:
        archive = self.root / "module-arm64.zip"
        write_zip(archive, entries_for_arch("arm64"))

        result = self.run_verifier(archive, "arm64")

        assert result.returncode == 0, result.stderr

    def test_rejects_other_architecture_in_specific_package(self) -> None:
        self.assert_rejected(
            good_entries(),
            "unexpected architecture payload: arm",
            arch="arm64",
        )
