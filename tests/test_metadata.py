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
        assert props['id'] == 'tailscale-ksu'
        assert props['name'] == 'Tailscale for KSU'
        assert props['version'] == '2.1.0'
        assert int(props['versionCode']) == 20100000
        assert props['updateJson'] == 'https://modules.kernelsu.org/api/v1/modules/tailscale-ksu/update.json'

    def test_store_metadata_preserves_provenance(self):
        assert (ROOT / 'module.json').is_file(), 'Store metadata is missing'
        meta = json.loads((ROOT / 'module.json').read_text())
        assert not meta['metamodule']
        assert meta['sourceUrl'] == 'https://github.com/Hubedge/Tailscale-KSU'
        assert meta['summary']
        authors = {author['name'] for author in meta['additionalAuthors']}
        assert 'ryukora' in authors
        assert 'ANASFANANI' in authors
        assert 'WayneShao' in authors

    def test_predecessor_update_feeds_are_not_republished_for_the_new_id(self):
        assert not (ROOT / 'update.json').exists()
        assert not (ROOT / 'update-kernelsu.json').exists()
