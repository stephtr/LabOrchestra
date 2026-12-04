"""The generated reference pages of the documentation say what the code says (python docs/gen/generate.py rewrites them)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_generated_reference_is_up_to_date():
    done = subprocess.run([sys.executable, str(ROOT / "docs/gen/generate.py"), "--check"], capture_output=True, text=True, cwd=ROOT)
    assert done.returncode == 0, done.stdout + done.stderr
