import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestMetadata:
    def test_bundled_tailscale_version_matches_dependency_pin(self):
        dependencies = json.loads((ROOT / 'files/binaries.json').read_text())
        assert (
            (ROOT / 'files/VERSION.txt').read_text(encoding='ascii').strip()
            == f"v{dependencies['tailscale']['version']}"
        )

    def test_current_release_identity(self):
        props = dict(line.split('=', 1) for line in (ROOT / 'module.prop').read_text().splitlines() if '=' in line)
        assert props['id'] == 'kernelsu-tailscaled'
        assert props['name'] == 'KernelSU-Tailscaled'
        assert props['version'] == '2.0.7-beta.2'
        assert int(props['versionCode']) == 20000026
        assert '/KernelSU-Tailscaled/' in props['updateJson']
        assert props['updateJson'].rsplit('/', 1)[-1] != 'update.json'

    def test_store_metadata_preserves_provenance(self):
        assert (ROOT / 'module.json').is_file(), 'Store metadata is missing'
        meta = json.loads((ROOT / 'module.json').read_text())
        assert not meta['metamodule']
        assert meta['sourceUrl'] == 'https://github.com/WayneShao/KernelSU-Tailscaled'
        assert meta['summary']
        authors = {author['name'] for author in meta['additionalAuthors']}
        assert 'ryukora' in authors
        assert 'ANASFANANI' in authors

    def test_retired_feed_is_absent_and_stable_feed_remains_published_release(self):
        assert not (ROOT / 'update.json').exists()
        meta = json.loads((ROOT / 'update-kernelsu.json').read_text())
        assert meta['version'] == 'v2.0.5'
        assert meta['versionCode'] == 20000017
        assert '/v2.0.5/KernelSU-Tailscaled-v2.0.5.zip' in meta['zipUrl']
