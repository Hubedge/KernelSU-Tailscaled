import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PARSER = ROOT / 'tailscale/scripts/process-args.awk'


@pytest.mark.skipif(os.name != 'posix', reason='POSIX required')
class TestProcessArguments:
    @pytest.fixture(
        autouse=True,
        params=[
            pytest.param(['awk'], id="host"),
            pytest.param([shutil.which('busybox') or 'busybox', 'awk'], id="busybox",
                         marks=pytest.mark.skipif(not shutil.which('busybox'), reason="BusyBox awk required")),
        ],
    )
    def parser_command(self, request):
        self.command = request.param

    def parse(self, payload, identity='/bin/daemon', required='--socket=/run/daemon.sock'):
        return subprocess.run(
            [*self.command, '-f', str(PARSER)], input=payload, capture_output=True,
            env=dict(os.environ, KST_PROCESS_IDENTITY=identity, KST_PROCESS_ARGUMENT=required),
            timeout=3,
        )

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            (b'/bin/daemon\0--socket=/run/daemon.sock\0', b'1 1\n'),
            (b'/bin/daemon-extra\0--socket=/run/daemon.sock\0', b'0 1\n'),
            (b'/bin/daemon\0--socket=/run/daemon.sock-extra\0', b'1 0\n'),
            (b'/bin/daemon\n--socket=/run/daemon.sock\0', b'0 0\n'),
        ],
        ids=["complete", "identity-prefix", "argument-prefix", "newline"],
    )
    def test_matches_complete_arguments_only(self, payload, expected):
        result = self.parse(payload)
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected

    def test_preserves_literal_escapes_newlines_and_spaces(self):
        identity = '/path with spaces/daemon\\name'
        required = '--socket=/path\nwith\\escapes'
        result = self.parse((identity + '\0' + required + '\0').encode(), identity, required)
        assert result.returncode == 0, result.stderr
        assert result.stdout == b'1 1\n'

    def test_optional_argument_and_empty_cmdline(self):
        assert self.parse(b'/bin/daemon\0', required='').stdout == b'1 1\n'
        assert self.parse(b'').stdout == b'0 0\n'

    def test_read_error_does_not_report_success(self):
        result = subprocess.run([*self.command, '-f', str(PARSER), '/proc/does-not-exist/cmdline'],
                                capture_output=True, timeout=3)
        assert result.returncode != 0

    def test_read_from_exited_process_fails_promptly(self):
        process = subprocess.Popen(['sleep', '30'])
        try:
            with open(f'/proc/{process.pid}/cmdline', 'rb', buffering=0) as stream:
                process.terminate()
                process.wait(timeout=3)
                result = subprocess.run([*self.command, '-f', str(PARSER)], stdin=stream,
                                        capture_output=True, timeout=3)
                assert result.returncode != 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
