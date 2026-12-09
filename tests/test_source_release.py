import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class TestSourceRelease:
    @pytest.fixture(autouse=True)
    def setup_release(self, tmp_path):
        self.root = tmp_path
        self.tag = "v2.1.0"
        self.release = {
            "tag_name": self.tag,
            "draft": False,
            "prerelease": False,
            "immutable": True,
            "assets": [],
        }
        packages = self.root / "dist"
        packages.mkdir()
        for prefix in ("Tailscale-KSU", "Tailscale-KSU-arm", "Tailscale-KSU-arm64"):
            archive = packages / f"{prefix}-{self.tag}.zip"
            archive.write_bytes(prefix.encode())
            self.release["assets"].append({
                "name": archive.name,
                "content_type": "application/zip",
                "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest(),
            })
        workflow = (ROOT / ".github/workflows/publish-source.yml").read_text()
        publication = workflow.split("- name: Publish or resume the verified release", 1)[1]
        self.checks = [
            textwrap.dedent(code)
            for code in re.findall(r"python - <<'PY'\n(.*?)\n          PY", publication, re.S)
        ]
        assert len(self.checks) == 2

    def run_check(self, index):
        (self.root / "release.json").write_text(json.dumps(self.release))
        return subprocess.run(
            [sys.executable, "-c", self.checks[index]],
            cwd=self.root,
            env={**os.environ, "RELEASE_TAG": self.tag},
            capture_output=True,
            text=True,
        )

    @pytest.mark.parametrize("prerelease", [False, True])
    def test_accepts_complete_stable_and_prerelease_publications(self, prerelease):
        if prerelease:
            self.tag += "-beta.1"
            self.release["tag_name"] = self.tag
            self.release["prerelease"] = True
            for asset in self.release["assets"]:
                original = self.root / "dist" / asset["name"]
                asset["name"] = asset["name"].replace("v2.1.0", self.tag)
                original.rename(original.with_name(asset["name"]))

        for index in range(2):
            result = self.run_check(index)
            assert result.returncode == 0, result.stderr

    def test_accepts_draft_assets_before_publication(self):
        self.release["draft"] = True
        self.release["immutable"] = False

        result = self.run_check(0)

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("mutation", ["mime", "digest", "missing", "duplicate", "another-version"])
    def test_rejects_invalid_release_assets(self, mutation):
        if mutation == "mime":
            self.release["assets"][0]["content_type"] = "application/octet-stream"
        elif mutation == "digest":
            self.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        elif mutation == "missing":
            self.release["assets"].pop(0)
        elif mutation == "duplicate":
            self.release["assets"].append(self.release["assets"][0].copy())
        else:
            self.release["assets"].append({"name": "Tailscale-KSU-v2.1.1.zip"})

        assert self.run_check(0).returncode != 0

    def test_rejects_missing_universal_zip_even_when_release_matches_local_files(self):
        asset = self.release["assets"].pop(0)
        (self.root / "dist" / asset["name"]).unlink()

        assert self.run_check(0).returncode != 0

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("tag_name", "v2.1.1"),
            ("draft", True),
            ("prerelease", True),
            ("immutable", False),
        ],
    )
    def test_rejects_incorrect_final_release_state(self, key, value):
        self.release[key] = value

        assert self.run_check(1).returncode != 0

    def test_rejects_prerelease_published_as_stable(self):
        self.tag += "-beta.1"
        self.release["tag_name"] = self.tag

        assert self.run_check(1).returncode != 0
