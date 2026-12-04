from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "src" / "session_control" / "static" / "app.js"


def test_web_script_is_valid_javascript():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    subprocess.run(["node", "--check", str(SCRIPT)], check=True)


def test_web_script_reconciles_mutations_without_reload():
    source = SCRIPT.read_text()

    assert 'headers: { "X-Requested-With": "fetch" }' in source
    assert "result.deleted_ids" in source
    assert "location.reload" not in source
