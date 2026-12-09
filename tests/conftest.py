import os
from pathlib import Path

import pytest

from tests.runtime.harness import RuntimeHarness


@pytest.fixture
def runtime(tmp_path):
    if os.name != "posix" or not Path("/proc").exists():
        pytest.skip("Linux runtime tests; run in WSL")
    harness = RuntimeHarness()
    harness.prepare(tmp_path)
    try:
        yield harness
    finally:
        harness.close()
