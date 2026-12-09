#!/usr/bin/env python3
"""Validate draft or published GitHub release assets against local packages."""

import argparse
import hashlib
import json
from pathlib import Path


def verify_release(release, tag, packages, *, published=False, allow_missing=False):
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(release["tag_name"] == tag, "release tag does not match")
    require(release["prerelease"] is ("-" in tag), "incorrect prerelease status")
    if published or release["draft"] is False:
        require(release["draft"] is False, "release is still a draft")
        require(release["immutable"] is True, "published release is not immutable")

    files = {p.name: p for p in packages.glob("*.zip")}
    expected = {
        f"Tailscale-KSU-{tag}.zip",
        f"Tailscale-KSU-arm-{tag}.zip",
        f"Tailscale-KSU-arm64-{tag}.zip",
    }
    require(files.keys() == expected, "local packages do not match the expected bundle")
    assets = release["assets"]
    names = {asset["name"] for asset in assets}
    require(len(names) == len(assets), "duplicate release assets")
    require(names <= expected, "unexpected release assets")
    missing = expected - names
    if missing:
        require(allow_missing and release["draft"] is True, "missing release assets")
    for asset in assets:
        require(
            asset["content_type"] in ("application/zip", "application/x-zip-compressed"),
            f"incorrect content type: {asset['name']}",
        )
        digest = hashlib.sha256(files[asset["name"]].read_bytes()).hexdigest()
        require(asset["digest"] == "sha256:" + digest, f"digest mismatch: {asset['name']}")
    return sorted(missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--packages", required=True, type=Path)
    parser.add_argument("--published", action="store_true")
    parser.add_argument("--allow-missing", action="store_true")
    args = parser.parse_args()
    try:
        missing = verify_release(
            json.loads(args.release.read_text()),
            args.tag,
            args.packages,
            published=args.published,
            allow_missing=args.allow_missing,
        )
    except (KeyError, ValueError) as error:
        parser.exit(1, f"Release verification failed: {error}\n")
    for name in missing:
        print(name)


if __name__ == "__main__":
    main()
