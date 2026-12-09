import hashlib
import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "scripts" / "build_release.py"
VERIFIER = ROOT / "scripts" / "verify-package.py"


def prepare_dependencies(source: Path, cache: bool = True) -> dict[str, bytes]:
    """Pin fixture payloads as upstream artifacts, optionally populating the cache."""
    version = (source / "files/VERSION.txt").read_text().strip().removeprefix("v")
    dependencies = {
        "tailscale": {"version": version, "archives": {}},
        "hev-socks5-tunnel": {"version": "2.6.8", "binaries": {}},
    }
    downloads = {}
    for arch in ("arm", "arm64"):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for binary in ("tailscale", "tailscaled"):
                data = (source / f"files/{binary}-{arch}").read_bytes()
                member = tarfile.TarInfo(f"tailscale_{version}_{arch}/{binary}")
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        artifacts = (
            (
                "tailscale",
                "archives",
                f"https://example.invalid/tailscale_{version}_{arch}.tgz",
                buffer.getvalue(),
            ),
            (
                "hev-socks5-tunnel",
                "binaries",
                f"https://example.invalid/hev-{arch}",
                (source / f"files/hev-socks5-tunnel-linux-{arch}").read_bytes(),
            ),
        )
        for project, kind, url, data in artifacts:
            digest = hashlib.sha256(data).hexdigest()
            dependencies[project][kind][arch] = {"url": url, "sha256": digest}
            downloads[url] = data
            if cache:
                cache_dir = source / ".binary-cache"
                cache_dir.mkdir(exist_ok=True)
                (cache_dir / digest).write_bytes(data)
    (source / "files/binaries.json").write_text(json.dumps(dependencies))
    names = ["files/VERSION.txt"] + [
        f"files/{binary}-{arch}"
        for arch in ("arm", "arm64")
        for binary in ("tailscale", "tailscaled", "hev-socks5-tunnel-linux")
    ]
    (source / "files/manifest.sha256").write_text(
        "".join(
            f"{hashlib.sha256((source / name).read_bytes()).hexdigest()}  {name}\n"
            for name in sorted(names)
        )
    )
    return downloads


def make_source(root: Path) -> None:
    files = {
        "module.prop": b"id=tailscale-ksu\nname=Tailscale for KSU\nversion=1.2.3.4\nversionCode=01020304\nauthor=test\ndescription=test\n",
        "control.sh": b"#!/system/bin/sh\nexit 0\n",
        "tailscale.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/bundle-lib.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/runtime-control.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/install-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/activate-runtime.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/migrate-legacy.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/status-summary.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/hot-finalize.sh": b"#!/system/bin/sh\nexit 0\n",
        "scripts/service-entry.sh": b"#!/system/bin/sh\n# Tailscale for KSU owned general boot script.\nexit 0\n",
        "customize.sh": b"#!/system/bin/sh\nexit 0\n",
        "service.sh": b"#!/system/bin/sh\nexit 0\n",
        "action.sh": b"#!/system/bin/sh\nexit 0\n",
        "uninstall.sh": b"#!/system/bin/sh\nexit 0\n",
        "skip_mount": b"\n",
        "LICENSE": b"test license\n",
        "NOTICE": b"test notice\n",
        "THIRD_PARTY_LICENSES.txt": b"test third-party licenses\n",
        "META-INF/com/google/android/update-binary": b"#!/sbin/sh\nexit 0\n",
        "META-INF/com/google/android/updater-script": b"#MAGISK\n",
        "webroot/index.html": b"<!doctype html><title>Tailscale</title>\n",
        "webroot/licenses/Apache-2.0.txt": b"Apache License 2.0 fixture\n",
        "webroot/licenses/Lucide.txt": b"Lucide license fixture\n",
        "tailscale/config/module.conf": b"MODE=native\n",
        "tailscale/scripts/tailscale-service": b"#!/system/bin/sh\nexit 0\n",
        "files/VERSION.txt": b"v1.2.3\n",
        "files/tailscale-arm": b"arm-cli",
        "files/tailscaled-arm": b"arm-daemon",
        "files/hev-socks5-tunnel-linux-arm": b"arm-tunnel",
        "files/tailscale-arm64": b"arm64-cli",
        "files/tailscaled-arm64": b"arm64-daemon",
        "files/hev-socks5-tunnel-linux-arm64": b"arm64-tunnel",
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def build(source: Path, output: Path) -> subprocess.CompletedProcess[str]:
    prepare_dependencies(source)
    return subprocess.run(
        [
            sys.executable,
            str(BUILDER),
            "--source",
            str(source),
            "--output",
            str(output),
            "--use-existing-binaries",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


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
            "Tailscale-KSU-v1.2.3.4.zip": "all",
            "Tailscale-KSU-arm-v1.2.3.4.zip": "arm",
            "Tailscale-KSU-arm64-v1.2.3.4.zip": "arm64",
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
        with zipfile.ZipFile(output / "Tailscale-KSU-v1.2.3.4.zip") as archive:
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
