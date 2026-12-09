import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

from tests.support.package import BUILDER, build, make_source, prepare_dependencies

ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify-package.py"


class TestReleaseBuilder:
    def test_builds_verified_reproducible_architecture_packages(self, tmp_path) -> None:
        temp = tmp_path
        source = temp / "source"
        first = temp / "first"
        second = temp / "second"
        make_source(source)
        # Catalog metadata, including a stale legacy file, stays out of packages.
        (source / "module.yaml").write_bytes((ROOT / "module.yaml").read_bytes())
        (source / "module.json").write_text('{"metamodule":false}\n')
        customize_before = (source / "customize.sh").read_bytes()

        first_result = build(source, first)
        second_result = build(source, second)

        assert first_result.returncode == 0, first_result.stderr
        assert second_result.returncode == 0, second_result.stderr
        expected = {
            "Tailscale-KSU-v2.1.0.zip": "all",
            "Tailscale-KSU-arm-v2.1.0.zip": "arm",
            "Tailscale-KSU-arm64-v2.1.0.zip": "arm64",
        }
        assert expected.keys() == {path.name for path in first.glob("*.zip")}
        for name, arch in expected.items():
            first_zip = first / name
            second_zip = second / name
            assert (
                hashlib.sha256(first_zip.read_bytes()).digest()
                == hashlib.sha256(second_zip.read_bytes()).digest()
            )
            verified = subprocess.run(
                [
                    sys.executable,
                    str(VERIFIER),
                    "--zip",
                    str(first_zip),
                    "--arch",
                    arch,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            assert verified.returncode == 0, verified.stderr
            with zipfile.ZipFile(first_zip) as archive:
                names = set(archive.namelist())
                assert "META-INF/com/google/android/update-binary" in names
                assert "module.json" not in names
                assert "module.yaml" not in names
                for license_file in ("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt"):
                    assert archive.read(license_file) == (source / license_file).read_bytes()
                architectures = ("arm", "arm64") if arch == "all" else (arch,)
                for selected in architectures:
                    manifest = dict(
                        line.split("  ", 1)[::-1]
                        for line in archive.read(f"files/bundle-{selected}.sha256")
                        .decode()
                        .splitlines()
                    )
                    assert (
                        hashlib.sha256(
                            archive.read(f"files/tailscale-{selected}")
                        ).hexdigest()
                        == manifest["bin/tailscale"]
                    )
                    assert "control.sh" in manifest
                    assert "tailscale.sh" in manifest
                    assert "scripts/activate-runtime.sh" in manifest
                    assert "bundle.sha256" not in manifest
                    assert "module.json" not in manifest
                    assert "module.yaml" not in manifest
                    assert (
                        hashlib.sha256(archive.read("module.prop")).hexdigest()
                        == manifest["module.prop"]
                    )
                update_binary_mode = (
                    archive.getinfo(
                        "META-INF/com/google/android/update-binary"
                    ).external_attr
                    >> 16
                ) & 0o777
                assert update_binary_mode == 0o755
                assert (archive.getinfo("tailscale.sh").external_attr >> 16) & 0o777 == 0o755
                assert "skip_mount" in names
                assert not any(path.startswith("system/") for path in names)
                if arch != "all":
                    other = "arm64" if arch == "arm" else "arm"
                    assert f"files/tailscale-{other}" not in names
        assert customize_before == (source / "customize.sh").read_bytes()

    def test_clean_source_builds_offline_without_writing_tracked_files(
        self, tmp_path
    ) -> None:
        source = tmp_path / "source"
        make_source(source)
        prepare_dependencies(source)
        for name in (source / "files").iterdir():
            if name.name.startswith(
                ("tailscale-", "tailscaled-", "hev-socks5-tunnel-")
            ):
                name.unlink()
        before = {
            str(path.relative_to(source)): path.read_bytes()
            for path in source.rglob("*")
            if path.is_file()
        }
        output = tmp_path / "packages"
        result = subprocess.run(
            [
                sys.executable,
                str(BUILDER),
                "--source",
                str(source),
                "--output",
                str(output),
                "--offline",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert len(list(output.glob("*.zip"))) == 3
        assert before == {
            str(path.relative_to(source)): path.read_bytes()
            for path in source.rglob("*")
            if path.is_file()
        }
        with zipfile.ZipFile(output / "Tailscale-KSU-v2.1.0.zip") as archive:
            assert archive.read("files/tailscale-arm") == b"arm-cli"
            assert (
                archive.read("files/hev-socks5-tunnel-linux-arm64") == b"arm64-tunnel"
            )
            assert "files/binaries.json" not in archive.namelist()

    def test_bad_payload_pin_fails_before_writing_packages(self, tmp_path) -> None:
        source = tmp_path / "source"
        make_source(source)
        prepare_dependencies(source)
        pins = source / "files/manifest.sha256"
        pins.write_text(
            pins.read_text().replace(hashlib.sha256(b"arm-cli").hexdigest(), "0" * 64)
        )
        output = tmp_path / "packages"
        result = subprocess.run(
            [
                sys.executable,
                str(BUILDER),
                "--source",
                str(source),
                "--output",
                str(output),
                "--offline",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "SHA-256 mismatch: files/tailscale-arm" in result.stderr
        assert not output.exists()
