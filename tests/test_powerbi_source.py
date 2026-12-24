"""Keep the source-only Power BI project bound to the documented export contract."""

import shutil
import subprocess
import sys
from pathlib import Path


def test_powerbi_source_contract():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "examples/powerbi/qa/check_contract.py")],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS 15 visual bindings, 7 visual bounds" in result.stdout


def test_powerbi_source_rejects_missing_visual(tmp_path):
    root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "powerbi"
    shutil.copytree(root / "examples/powerbi", staged)
    next(staged.rglob("visual.json")).unlink()
    result = subprocess.run(
        [sys.executable, str(staged / "qa/check_contract.py")],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Expected 7 visuals, found 6" in result.stderr
