import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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

    def run_check(self, *, published=False, allow_missing=False):
        (self.root / "release.json").write_text(json.dumps(self.release))
        command = [
            sys.executable, str(ROOT / "scripts/verify-source-release.py"),
            "--tag", self.tag, "--release", "release.json", "--packages", "dist",
        ]
        if published:
            command.append("--published")
        if allow_missing:
            command.append("--allow-missing")
        return subprocess.run(
            command,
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

        for published in (False, True):
            result = self.run_check(published=published)
            assert result.returncode == 0, result.stderr

    def test_accepts_draft_assets_before_publication(self):
        self.release["draft"] = True
        self.release["immutable"] = False

        result = self.run_check()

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

        assert self.run_check().returncode != 0

    def test_rejects_missing_universal_zip_even_when_release_matches_local_files(self):
        asset = self.release["assets"].pop(0)
        (self.root / "dist" / asset["name"]).unlink()

        assert self.run_check().returncode != 0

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

        assert self.run_check(published=True).returncode != 0

    def test_rejects_prerelease_published_as_stable(self):
        self.tag += "-beta.1"
        self.release["tag_name"] = self.tag

        assert self.run_check(published=True).returncode != 0

    def test_lists_only_missing_draft_assets_for_resumption(self):
        self.release["draft"] = True
        self.release["immutable"] = False
        missing = self.release["assets"].pop()

        result = self.run_check(allow_missing=True)

        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [missing["name"]]
        assert self.run_check().returncode != 0

    def test_rejects_conflicting_assets_before_resuming_uploads(self):
        self.release["draft"] = True
        self.release["assets"].pop()
        self.release["assets"][0]["digest"] = "sha256:" + "0" * 64

        result = self.run_check(allow_missing=True)

        assert result.returncode != 0
        assert not result.stdout

    def test_never_resumes_missing_assets_on_a_published_release(self):
        self.release["assets"].pop()

        assert self.run_check(allow_missing=True).returncode != 0

    @pytest.mark.parametrize("prerelease", [False, True])
    def test_draft_preparation_never_publishes(self, prerelease):
        if prerelease:
            old_tag = self.tag
            self.tag += "-beta.1"
            for archive in (self.root / "dist").glob("*.zip"):
                archive.rename(archive.with_name(archive.name.replace(old_tag, self.tag)))
        self.release = None

        result, release, calls = self.run_preparation()

        assert result.returncode == 0, result.stderr
        assert release["draft"] is True
        assert release["prerelease"] is prerelease
        assert len(release["assets"]) == 3
        assert release["body"] == "Initial notes"
        assert not any(call[:2] == ["release", "edit"] for call in calls)

    def test_preparation_preserves_existing_assets_and_edited_notes(self):
        self.release["draft"] = True
        self.release["immutable"] = False
        self.release["body"] = "Maintainer's edited notes"
        original = self.release["assets"][0]
        self.release["assets"] = [original]

        result, release, calls = self.run_preparation()

        assert result.returncode == 0, result.stderr
        assert release["draft"] is True
        assert release["body"] == "Maintainer's edited notes"
        assert release["assets"][0] == original
        uploads = [call for call in calls if call[:2] == ["release", "upload"]]
        assert len(uploads) == 2
        assert all(Path(call[3]).name != original["name"] for call in uploads)

    def test_preparation_does_not_modify_a_complete_published_release(self):
        original = json.loads(json.dumps(self.release))

        result, release, calls = self.run_preparation()

        assert result.returncode == 0, result.stderr
        assert release == original
        assert all(call[0] == "api" or call[:2] == ["release", "view"] for call in calls)

    def test_preparation_fails_without_uploading_when_existing_assets_conflict(self):
        self.release["draft"] = True
        self.release["assets"].pop()
        self.release["assets"][0]["digest"] = "sha256:" + "0" * 64

        result, _, calls = self.run_preparation()

        assert result.returncode != 0
        assert not any(call[:2] == ["release", "upload"] for call in calls)

    def run_preparation(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        shutil.copy(ROOT / "scripts/verify-source-release.py", scripts)
        (self.root / "CHANGELOG.txt").write_text("Initial notes")
        (self.root / "gh-state.json").write_text(json.dumps(self.release))
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_gh = fake_bin / "gh"
        fake_gh.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake_gh.chmod(0o755)
        workflow = yaml.safe_load((ROOT / ".github/workflows/publish-source.yml").read_text())
        step = next(
            step for step in workflow["jobs"]["prepare"]["steps"]
            if step["name"] == "Prepare or resume the verified draft"
        )
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
            cwd=self.root,
            env={
                **os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                "RELEASE_TAG": self.tag, "GITHUB_REPOSITORY": "Hubedge/Tailscale-KSU",
            },
            capture_output=True,
            text=True,
        )
        release = json.loads((self.root / "gh-state.json").read_text())
        calls = [json.loads(line) for line in (self.root / "gh-calls.jsonl").read_text().splitlines()]
        return result, release, calls


FAKE_GH = """
import hashlib
import json
import sys
from pathlib import Path

args = sys.argv[1:]
with Path("gh-calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\\n")
state = Path("gh-state.json")
release = json.loads(state.read_text())
if args[:2] == ["release", "view"]:
    if release is None:
        sys.exit(1)
    print(123)
elif args[:2] == ["release", "create"]:
    assert "--draft" in args
    assert "--verify-tag" in args
    assert release is None
    release = {
        "tag_name": args[2], "draft": True, "immutable": False,
        "prerelease": "--prerelease" in args, "assets": [],
        "body": Path(args[args.index("--notes-file") + 1]).read_text(),
    }
elif args[:2] == ["release", "upload"]:
    assert release["draft"] is True
    assert "--clobber" not in args
    archive = Path(args[3])
    assert not any(a["name"] == archive.name for a in release["assets"])
    release["assets"].append({
        "name": archive.name, "content_type": "application/zip",
        "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest(),
    })
elif args[0] == "api":
    print(json.dumps(release))
else:
    raise AssertionError("Unexpected GitHub mutation: " + repr(args))
state.write_text(json.dumps(release))
"""
