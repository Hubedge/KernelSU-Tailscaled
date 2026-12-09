import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "tailscale/scripts"


@pytest.fixture(params=["host", "busybox"])
def awk(request):
    binary = shutil.which("busybox" if request.param == "busybox" else "awk")
    if not binary:
        pytest.skip("Requested AWK implementation unavailable")
    return [binary, "awk"] if request.param == "busybox" else [binary]


def test_json_parser_handles_scalars_and_arrays(awk):
    payload = {
        "BackendState": "Running", "flag": True, "empty": None,
        "number": 123, "fraction": 1.25, "list": [False, None, 4],
    }
    result = subprocess.run(
        awk + ["-v", "action=backend", "-f", str(SCRIPTS / "json.awk")],
        input=json.dumps(payload), text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "Running"


@pytest.mark.parametrize("persistent", ["0", "1"])
def test_log_writer_has_a_real_disk_limit(tmp_path, awk, persistent):
    target = tmp_path / "fixture.log"
    result = subprocess.run(
        awk + ["-v", "persistent=" + persistent, "-v", "destination=" + str(target),
               "-f", str(SCRIPTS / "log-filter.awk")],
        input=("x" * 1000 + "\n") * 1000 + "tskey-auth-SECRET\nlast line\n",
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert target.stat().st_size <= 262144
    assert target.read_text().endswith("[REDACTED sensitive log entry]\nlast line\n")


@pytest.mark.parametrize("text", [
    '{"BackendState":"Running","BackendState":"Stopped"}',
    '{"BackendState":"Running","x":01}',
    '{"BackendState":"Running","x":[1,]}',
    '{"BackendState":"Running"} garbage',
])
def test_json_parser_rejects_duplicate_keys_and_malformed_literals(awk, text):
    result = subprocess.run(
        awk + ["-v", "action=status", "-f", str(SCRIPTS / "json.awk")],
        input=text, text=True, capture_output=True,
    )
    assert result.returncode != 0, text
