import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class TestMetadata:
    def test_bundled_tailscale_version_matches_dependency_pin(self):
        dependencies = json.loads((ROOT / 'files/binaries.json').read_text())
        assert (
            (ROOT / 'files/VERSION.txt').read_text(encoding='ascii').strip()
            == f"v{dependencies['tailscale']['version']}"
        )

    def test_module_identity_and_release_metadata(self):
        props = dict(line.split('=', 1) for line in (ROOT / 'module.prop').read_text().splitlines() if '=' in line)
        assert props['id'] == 'tailscale-ksu'
        assert props['name'] == 'Tailscale for KSU'
        assert re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?', props['version'])
        assert re.fullmatch(r'[1-9][0-9]{0,9}', props['versionCode'])
        assert int(props['versionCode']) <= 2147483647
        assert props['updateJson'] == 'https://modules.kernelsu.org/api/v1/modules/tailscale-ksu/update.json'

    def test_store_metadata_preserves_provenance(self):
        assert not (ROOT / 'module.json').exists()
        meta = yaml.safe_load((ROOT / 'module.yaml').read_text())
        assert meta['schemaVersion'] == 1
        assert meta['id'] == 'tailscale-ksu'
        assert meta['metamodule'] is False
        assert meta['homepage'] == 'https://github.com/Hubedge/Tailscale-KSU'
        assert meta['support'] == 'https://github.com/Hubedge/Tailscale-KSU/issues'
        assert meta['license'] == 'BSD-3-Clause'
        assert meta['summary']
        authors = {author['name']: author['url'] for author in meta['authors']}
        assert authors.items() >= {
            'Hubedge': 'https://github.com/Hubedge',
            'WayneShao': 'https://github.com/WayneShao',
            'ryukora': 'https://github.com/ryukora',
            'ANASFANANI': 'https://github.com/anasfanani',
        }.items()

    def test_predecessor_update_feeds_are_not_republished_for_the_new_id(self):
        assert not (ROOT / 'update.json').exists()
        assert not (ROOT / 'update-kernelsu.json').exists()
