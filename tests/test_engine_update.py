import hashlib
import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell required")
@pytest.mark.parametrize("shell", ["sh", "dash", "mksh", "busybox"])
@pytest.mark.parametrize(("candidate", "base", "accepted"), [
    ("1.104.2", "1.104.2", True),
    ("v1.104.2", "1.104.2", True),
    ("1.104.10", "v1.104.2", True),
    ("1.105.0", "1.104.99", True),
    ("2.0.0", "1.99999.99999", True),
    ("01.00002.00003", "1.2.3", True),
    ("1.104.1", "1.104.2", False),
    ("1.103.99", "1.104.2", False),
    ("0.99999.99999", "1.0.0", False),
    ("", "1.104.2", False),
    ("1.104", "1.104.2", False),
    ("1.104.2-beta", "1.104.2", False),
    ("1.104.2.0", "1.104.2", False),
    ("1.100000.0", "1.104.2", False),
    ("1.104.2\ninvalid", "1.104.2", False),
    ("1.104.2", "invalid\n1.104.2", False),
    ("1.104.2", "1.100000.0", False),
])
def test_engine_version_order_in_supported_shells(shell, candidate, base, accepted):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip("Requested shell unavailable")
    command = [executable, "ash"] if shell == "busybox" else [executable]
    result = subprocess.run(
        command + ["-c", '. "$1"; engine_at_least "$2" "$3"', "version-check",
                   str(ROOT / "tailscale/scripts/engine-lib.sh"), candidate, base],
        text=True, capture_output=True, timeout=5,
    )
    assert (result.returncode == 0) == accepted, result.stderr


@pytest.mark.skipif(os.name != "posix" or not shutil.which("busybox"), reason="BusyBox required")
def test_engine_version_order_uses_busybox_without_path_awk(tmp_path):
    (tmp_path / "grep").symlink_to(shutil.which("grep"))
    env = dict(os.environ, PATH=str(tmp_path), KST_BUSYBOX=shutil.which("busybox"))
    result = subprocess.run(
        [shutil.which("sh"), "-c", '. "$1"; engine_at_least 1.104.10 v1.104.2',
         "version-check", str(ROOT / "tailscale/scripts/engine-lib.sh")],
        env=env, text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != 'posix', reason='POSIX shell required')
class TestEngineUpdate:
    @pytest.fixture(autouse=True)
    def setup_engine(self, tmp_path):
        self.root = tmp_path
        self.bundle = self.root / 'bundle'
        self.state = self.root / 'state'
        self.bundle.mkdir()
        self.state.mkdir()
        (self.bundle / 'engine-version').write_text('v1.104.2\n')
        (self.bundle / 'bin').mkdir()
        (self.bundle / 'tailscale/scripts').mkdir(parents=True)
        shutil.copyfile(ROOT / 'tailscale/scripts/engine-lib.sh',
                        self.bundle / 'tailscale/scripts/engine-lib.sh')
        self.env = dict(os.environ, BUNDLE_DIR=str(self.bundle), TS_DIR=str(self.state))

    def run_shell(self, code):
        bundle = ROOT / 'scripts/bundle-lib.sh'
        common = ROOT / 'tailscale/scripts/common.sh'
        script = f'. "{bundle}"; . "{common}";\nengine_test() {{\n{code}\n}}\nwith_control_lock engine_test'
        return subprocess.run(['sh', '-c', script],
                              env=self.env, text=True, capture_output=True)

    def test_bundled_engine_is_default(self):
        result = self.run_shell('engine_select; printf "%s" "$ENGINE_DIR"')
        assert result.returncode == 0, result.stderr
        assert result.stdout == str(self.bundle)

    def test_selected_verified_engine_is_preserved_across_module_upgrade(self):
        engine = self.state / 'engines' / '1.106.0-arm64'
        (engine / 'bin').mkdir(parents=True)
        (engine / 'engine-version').write_text('1.106.0\n')
        (self.state / 'engine-current').symlink_to(engine)
        result = self.run_shell('engine_select; printf "%s" "$ENGINE_DIR"')
        assert result.returncode == 0, result.stderr
        assert result.stdout == str(engine)
        (self.bundle / 'engine-version').write_text('1.108.0\n')
        assert (
            self.run_shell('engine_select; printf "%s" "$ENGINE_DIR"').stdout
            == str(self.bundle)
        )

    def test_external_engine_pointer_is_rejected(self):
        (self.state / 'engine-current').symlink_to(self.bundle)
        result = self.run_shell('engine_select')
        assert result.returncode != 0

    @pytest.mark.parametrize("version", ['1.2.3/../../x', '1.2.3;id', '1.2', 'latest', '1.2.3-beta'])
    def test_version_validation_rejects_shell_and_path_syntax(self, version):
        result = self.run_shell(f"engine_valid_version '{version}'")
        assert result.returncode != 0

    def test_version_validation_accepts_release_version(self):
        assert self.run_shell("engine_valid_version '1.104.2'").returncode == 0

    def test_checksum_verification_detects_tampered_engine(self):
        for name in ('tailscale', 'tailscaled'):
            (self.bundle / 'bin' / name).write_bytes(b'original executable')
        names = ('bin/tailscale', 'bin/tailscaled', 'engine-version')
        (self.bundle / 'engine.sha256').write_text(''.join(
            f'{hashlib.sha256((self.bundle / name).read_bytes()).hexdigest()}  {name}\n'
            for name in names))
        assert self.run_shell('engine_verify "$BUNDLE_DIR"').returncode == 0
        (self.bundle / 'bin/tailscaled').write_bytes(b'tampered')
        assert self.run_shell('engine_verify "$BUNDLE_DIR"').returncode != 0

    def prepare_transaction(self):
        engine = self.state / 'engines' / '1.106.0-arm64'
        (engine / 'bin').mkdir(parents=True)
        for name in ('tailscale', 'tailscaled'):
            (engine / 'bin' / name).write_bytes(b'candidate')
        (engine / 'engine-version').write_text('1.106.0\n')
        names = ('bin/tailscale', 'bin/tailscaled', 'engine-version')
        (engine / 'engine.sha256').write_text(''.join(
            f'{hashlib.sha256((engine / name).read_bytes()).hexdigest()}  {name}\n'
            for name in names))
        (self.state / 'engine-ready').symlink_to(engine)
        (self.state / 'run').mkdir()
        (self.state / 'run/wanted').write_text('1\n')
        (self.state / 'tailscaled.state').write_text('original identity')
        return engine

    def transaction(self, action='engine_apply', fail=False, disabled=False):
        update = ROOT / 'tailscale/scripts/engine-update.sh'
        return self.run_shell(f'''
          . "{update}"
          RUN_DIR="$TS_DIR/run"; STATE_FILE="$TS_DIR/tailscaled.state"
          SOCKET_FILE="$RUN_DIR/socket"
          cli_json() {{ printf 'NeedsLogin'; }}
          module_disabled() {{ return {0 if disabled else 1}; }}
          json_escape() {{ printf '%s' "$1"; }}
          kst_pointer() {{ ln -s "$2" "$TS_DIR/.$1.new" && mv -Tf "$TS_DIR/.$1.new" "$TS_DIR/$1"; }}
          kst_runtime() {{
            printf '%s\\n' "$2" >> "$TS_DIR/calls"
            if [ "$2" = stop ]; then printf '0\\n' > "$RUN_DIR/wanted"; fi
            if [ "$2" = start ]; then printf '1\\n' > "$RUN_DIR/wanted"; fi
            if [ "$2" = start ] && [ -L "$TS_DIR/engine-current" ]; then
              printf 'candidate changed identity' > "$STATE_FILE"
              {'return 1' if fail else 'return 0'}
            fi
          }}
          {action}
        ''')

    def test_failed_activation_restores_identity_and_previous_selection(self):
        self.prepare_transaction()
        result = self.transaction(fail=True)
        assert result.returncode != 0
        assert not (self.state / 'engine-current').exists()
        assert (self.state / 'tailscaled.state').read_text() == 'original identity'
        assert not (self.state / 'engine-transaction').exists()
        assert (self.state / 'calls').read_text().splitlines() == ['stop', 'start', 'stop', 'start']

    def test_stopped_service_stays_stopped_after_engine_selection(self):
        engine = self.prepare_transaction()
        (self.state / 'run/wanted').write_text('0\n')
        result = self.transaction()
        assert result.returncode == 0, result.stderr
        assert (self.state / 'engine-current').resolve() == engine
        assert (self.state / 'calls').read_text().splitlines() == ['stop']
        assert (self.state / 'tailscaled.state').read_text() == 'original identity'

    def test_successful_apply_prunes_unreferenced_completed_engines(self):
        engine = self.prepare_transaction()
        obsolete = self.state / 'engines' / ('1.105.0-arm64-' + 'a' * 64)
        obsolete.mkdir()
        (obsolete / 'payload').write_text('obsolete')
        result = self.transaction()
        assert result.returncode == 0, result.stderr
        assert 'cleanup failed' not in result.stderr
        assert (self.state / 'engine-current').resolve() == engine
        assert not obsolete.exists()

    def test_interrupted_transaction_restores_saved_state(self):
        engine = self.prepare_transaction()
        journal = self.state / 'engine-transaction'
        journal.mkdir()
        (journal / 'previous').write_text('bundled\n')
        (journal / 'wanted').write_text('1\n')
        (journal / 'state-existed').touch()
        (journal / 'snapshot-ready').touch()
        (journal / 'tailscaled.state').write_text('saved identity')
        (self.state / 'engine-current').symlink_to(engine)
        result = self.transaction('engine_recover')
        assert result.returncode == 0, result.stderr
        assert (self.state / 'tailscaled.state').read_text() == 'saved identity'
        assert not (self.state / 'engine-current').exists()

    def test_interrupted_recovery_respects_later_disable(self):
        engine = self.prepare_transaction()
        journal = self.state / 'engine-transaction'
        journal.mkdir()
        (journal / 'previous').write_text('bundled\n')
        (journal / 'wanted').write_text('1\n')
        (self.state / 'engine-current').symlink_to(engine)
        result = self.transaction('engine_recover', disabled=True)
        assert result.returncode == 0, result.stderr
        assert (self.state / 'calls').read_text().splitlines() == ['stop']
        assert not journal.exists()

    def test_inert_partial_cleanup_is_not_treated_as_rollback(self):
        self.prepare_transaction()
        (self.state / '.engine-completed.123').mkdir()
        result = self.transaction('engine_recover')
        assert result.returncode == 0, result.stderr
        assert not (self.state / 'calls').exists()

    def test_invalid_recovery_metadata_does_not_stop_live_service(self):
        self.prepare_transaction()
        (self.state / 'engine-transaction').mkdir()
        result = self.transaction('engine_recover')
        assert result.returncode != 0
        assert not (self.state / 'calls').exists()

    def test_explicit_stop_intent_survives_recovery_and_next_engine_apply(self):
        self.prepare_transaction()
        journal = self.state / 'engine-transaction'
        journal.mkdir()
        (journal / 'previous').write_text('bundled\n')
        (journal / 'wanted').write_text('1\n')
        (journal / 'no-restart').touch()
        (self.state / 'run/wanted').write_text('0\n')
        result = self.transaction('engine_apply')
        assert result.returncode == 0, result.stderr
        assert 'start' not in (self.state / 'calls').read_text()

    def download_fixture(self, corrupt=False, symlink=False):
        download = self.root / 'download'
        download.mkdir()
        archive = download / 'archive'
        with tarfile.open(archive, 'w:gz') as tar:
            for name in ('tailscale', 'tailscaled'):
                data = b'#!/bin/sh\nprintf "1.106.0\\n"\n'
                member = tarfile.TarInfo(f'tailscale_1.106.0_arm64/{name}')
                member.size = len(data)
                if symlink and name == 'tailscaled':
                    member.type = tarfile.SYMTYPE
                    member.linkname = '/system/bin/sh'
                    member.size = 0
                tar.addfile(member, io.BytesIO(data) if member.isfile() else None)
        digest = '0' * 64 if corrupt else hashlib.sha256(archive.read_bytes()).hexdigest()
        (download / 'checksum').write_text(digest)
        fakebin = self.root / 'fakebin'
        fakebin.mkdir()
        (fakebin / 'uname').write_text('#!/bin/sh\necho aarch64\n')
        (fakebin / 'curl').write_text('''#!/usr/bin/env python3
import os, pathlib, sys, shutil
args = sys.argv[1:]
url = next(x for x in args if x.startswith('https://'))
source = 'checksum' if url.endswith('.sha256') else 'archive'
shutil.copyfile(pathlib.Path(os.environ['ENGINE_DOWNLOAD_FIXTURE']) / source,
                args[args.index('--output') + 1])
''')
        for path in fakebin.iterdir():
            path.chmod(0o755)
        self.env['PATH'] = str(fakebin) + ':' + os.environ['PATH']
        self.env['ENGINE_DOWNLOAD_FIXTURE'] = str(download)
        (self.state / 'engine-offer').write_text('1.106.0\n')
        (self.state / 'run').mkdir()

    def prepare_download(self):
        library = ROOT / 'tailscale/scripts/engine-update.sh'
        return self.run_shell(f'''
          . "{library}"
          RUN_DIR="$TS_DIR/run"
          bounded() {{ seconds=$1; shift; timeout "$seconds" "$@"; }}
          json_escape() {{ printf '%s' "$1"; }}
          kst_pointer() {{ ln -s "$2" "$TS_DIR/.$1.new" && mv -Tf "$TS_DIR/.$1.new" "$TS_DIR/$1"; }}
          engine_prepare
        ''')

    def test_verified_download_stages_both_binaries_without_selecting_them(self):
        self.download_fixture()
        result = self.prepare_download()
        assert result.returncode == 0, result.stderr
        assert (self.state / 'engine-ready/bin/tailscaled').exists()
        assert not (self.state / 'engine-current').exists()

    @pytest.mark.parametrize('pending', [False, True])
    def test_preparation_prunes_obsolete_engine_unless_recovery_is_pending(self, pending):
        self.download_fixture()
        obsolete = self.state / 'engines' / ('1.105.0-arm64-' + 'b' * 64)
        obsolete.mkdir(parents=True)
        (obsolete / 'payload').write_text('obsolete')
        if pending:
            (self.state / 'engine-transaction').mkdir()
        result = self.prepare_download()
        assert result.returncode == 0, result.stderr
        assert 'cleanup failed' not in result.stderr
        assert obsolete.exists() == pending
        assert (self.state / 'engine-ready/bin/tailscaled').exists()

    def test_corrupt_archive_never_becomes_staged_or_active(self):
        self.download_fixture(corrupt=True)
        result = self.prepare_download()
        assert result.returncode != 0
        assert not (self.state / 'engine-ready').exists()
        assert not (self.state / 'engine-current').exists()

    def test_symlink_archive_member_is_rejected(self):
        self.download_fixture(symlink=True)
        result = self.prepare_download()
        assert result.returncode != 0
        assert not (self.state / 'engine-ready').exists()
