#!/usr/bin/env python3
"""Check a published source release before KernelSU Portal submission; never write."""

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

SOURCE_REPO = "Hubedge/Tailscale-KSU"
ASSET_PATTERN = "Tailscale-KSU-v*.zip"
ZIP_TYPES = {"application/zip", "application/x-zip-compressed"}


def validate(archive: Path, release: dict) -> dict:
    spec = importlib.util.spec_from_file_location("package_verifier", Path(__file__).with_name("verify-package.py"))
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    verifier.verify(archive, "all")
    with zipfile.ZipFile(archive) as package:
        props = verifier.parse_module_prop(package.read("module.prop"))
        meta = json.loads(package.read("module.json"))
        infos = package.infolist()
    if archive.stat().st_size > 100 * 1024 * 1024:
        raise ValueError("Catalog ZIP exceeds 100 MiB")
    if len(infos) > 20_000 or sum(info.file_size for info in infos) > 512 * 1024 * 1024:
        raise ValueError("Catalog ZIP exceeds entry or uncompressed size limits")
    if any(info.file_size > max(info.compress_size, 1) * 200 for info in infos):
        raise ValueError("Catalog ZIP exceeds compression ratio limit")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", props["version"]):
        raise ValueError("Catalog submission requires a tested stable version")
    if meta.get("sourceUrl") != f"https://github.com/{SOURCE_REPO}":
        raise ValueError("Package sourceUrl does not identify this source repository")
    expected_name = f'Tailscale-KSU-v{props["version"]}.zip'
    if archive.name != expected_name:
        raise ValueError("Catalog requires the universal ZIP, not an architecture-specific asset")
    if release.get("tag_name") != f'v{props["version"]}':
        raise ValueError("Release tag does not match module version")
    if release.get("draft") is not False or release.get("prerelease") is not False or release.get("immutable") is not True:
        raise ValueError("Source release must be published, stable, and immutable")
    matching = [asset for asset in release.get("assets", []) if fnmatch.fnmatchcase(asset.get("name", ""), ASSET_PATTERN)]
    if len(matching) != 1 or matching[0].get("name") != expected_name:
        raise ValueError("Source release must contain exactly one matching universal ZIP")
    digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    if matching[0].get("content_type") not in ZIP_TYPES or matching[0].get("digest") != digest:
        raise ValueError("Source asset MIME type or SHA-256 digest does not match")
    return props


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{SOURCE_REPO}/releases/tags/{quote(args.tag, safe='')}"],
            text=True, capture_output=True, timeout=120, check=True,
        )
        release = json.loads(result.stdout)
        if not isinstance(release, dict):
            raise ValueError("Unexpected GitHub release response")
        validate(args.zip, release)
        print("Release checks passed; complete Precheck and Submit in the KernelSU Developer Portal.")
    except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
