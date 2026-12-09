import os
import subprocess
import sys
from pathlib import Path

import pytest

import selftest

ROOT = Path(__file__).resolve().parent.parent


def test_main_ignores_normal_launch():
    assert selftest.main([]) is None


@pytest.mark.skipif(not os.environ.get("DISPLAY") and sys.platform.startswith("linux"), reason="needs a display")
def test_selftest_passes_and_writes_report(tmp_path):
    report = tmp_path / "r.txt"
    proc = subprocess.run([sys.executable, str(ROOT / "app.py"), "--selftest", str(report)],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = report.read_text()
    assert "PASS imports" in text and "PASS tk" in text and "PASS build" in text and text.strip().endswith("OK")
