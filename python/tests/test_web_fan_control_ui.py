"""Verify fan form state across asynchronous saves and cached SPA visits."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.unit
def test_fan_control_page_lifecycle():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the Tools UI tests")
    script = Path(__file__).with_name("js") / "fan_control.mjs"
    result = subprocess.run(
        [node, "--test", str(script)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
