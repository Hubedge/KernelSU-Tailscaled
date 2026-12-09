import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILDER = ROOT / "scripts" / "build_release.py"


def source_entries() -> dict[str, bytes]:
    """A small source tree shared by package and installer fixtures."""
    return {
        "module.prop": b"id=tailscale-ksu\nname=Tailscale for KSU\nversion=2.1.0\nversionCode=20100000\nauthor=test\ndescription=test\n",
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
        "tailscale/scripts/common.sh": b"#!/system/bin/sh\nexit 0\n",
        "tailscale/scripts/tailscale-service": b"#!/system/bin/sh\nexit 0\n",
        "files/VERSION.txt": b"v1.2.3\n",
        "files/tailscale-arm": b"arm-cli",
        "files/tailscaled-arm": b"arm-daemon",
        "files/hev-socks5-tunnel-linux-arm": b"arm-tunnel",
        "files/tailscale-arm64": b"arm64-cli",
        "files/tailscaled-arm64": b"arm64-daemon",
        "files/hev-socks5-tunnel-linux-arm64": b"arm64-tunnel",
    }


def make_source(root: Path) -> None:
    for name, content in source_entries().items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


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
            "--offline",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
