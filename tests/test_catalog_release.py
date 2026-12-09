import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_package import good_entries, with_bundles, write_zip

ROOT = Path(__file__).resolve().parents[1]


class TestCatalogRelease:
    @pytest.fixture(autouse=True)
    def setup_release(self, tmp_path):
        spec = importlib.util.spec_from_file_location("catalog_release", ROOT / "scripts/check-catalog-release.py")
        self.catalog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.catalog)
        self.path = tmp_path / "Tailscale-KSU-v2.0.0.zip"
        self.entries = good_entries()
        self.entries["module.prop"] = self.entries["module.prop"].replace(b"version=1.102.3.1", b"version=2.0.0")
        self.entries["module.json"] = b'{"metamodule":false,"sourceUrl":"https://github.com/Hubedge/Tailscale-KSU"}\n'
        write_zip(self.path, with_bundles(self.entries))
        self.release = {
            "tag_name": "v2.0.0", "draft": False, "prerelease": False, "immutable": True,
            "assets": [{"name": self.path.name, "content_type": "application/zip",
                        "digest": "sha256:" + hashlib.sha256(self.path.read_bytes()).hexdigest()}],
        }

    def test_accepts_universal_release_alongside_architecture_specific_assets(self):
        self.release["assets"].extend([
            {"name": "Tailscale-KSU-arm-v2.0.0.zip"},
            {"name": "Tailscale-KSU-arm64-v2.0.0.zip"},
        ])
        assert self.catalog.validate(self.path, self.release)["version"] == "2.0.0"

    @pytest.mark.parametrize(
        ("key", "value", "error"),
        [
            ("immutable", False, "published, stable, and immutable"),
            ("draft", True, "published, stable, and immutable"),
            ("prerelease", True, "published, stable, and immutable"),
            ("tag_name", "v2.0.1", "Release tag does not match"),
        ],
    )
    def test_rejects_mutable_draft_prerelease_or_wrong_tag(self, key, value, error):
        self.release[key] = value
        with pytest.raises(ValueError, match=error):
            self.catalog.validate(self.path, self.release)

    @pytest.mark.parametrize(
        ("mutation", "error"),
        [
            ("mime", "MIME type or SHA-256 digest"),
            ("digest", "MIME type or SHA-256 digest"),
            ("missing", "exactly one matching universal ZIP"),
            ("duplicate", "exactly one matching universal ZIP"),
            ("another-version", "exactly one matching universal ZIP"),
        ],
    )
    def test_rejects_invalid_or_ambiguous_assets(self, mutation, error):
        if mutation == "mime":
            self.release["assets"][0]["content_type"] = "application/octet-stream"
        elif mutation == "digest":
            self.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        elif mutation == "missing":
            self.release["assets"] = []
        elif mutation == "another-version":
            self.release["assets"].append({"name": "Tailscale-KSU-v2.0.1.zip"})
        else:
            self.release["assets"] *= 2
        with pytest.raises(ValueError, match=error):
            self.catalog.validate(self.path, self.release)

    def test_rejects_package_pointing_to_predecessor_source(self):
        self.entries["module.json"] = b'{"metamodule":false,"sourceUrl":"https://github.com/WayneShao/KernelSU-Tailscaled"}\n'
        write_zip(self.path, with_bundles(self.entries))
        with pytest.raises(ValueError, match="sourceUrl"):
            self.catalog.validate(self.path, self.release)

    def test_rejects_beta_for_initial_stable_listing(self):
        self.entries["module.prop"] = self.entries["module.prop"].replace(b"version=2.0.0", b"version=2.0.0-beta.1")
        write_zip(self.path, with_bundles(self.entries))
        with pytest.raises(ValueError, match="stable"):
            self.catalog.validate(self.path, self.release)

    def test_cli_only_reads_source_release(self):
        response = subprocess.CompletedProcess([], 0, json.dumps(self.release), "")
        with patch.object(sys, "argv", ["check-catalog-release.py", "--zip", str(self.path), "--tag", "v2.0.0"]), \
             patch.object(self.catalog.subprocess, "run", return_value=response) as command:
            assert self.catalog.main() == 0
        command.assert_called_once()
        assert command.call_args.args[0] == [
            "gh", "api", "repos/Hubedge/Tailscale-KSU/releases/tags/v2.0.0",
        ]
