"""ledger.py on the command line: --help prints the usage, and a folder that isn't a debate is refused
before anything is written.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import subprocess
import sys
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts" / "ledger.py"


def run(*args: str, cwd: str | Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run ledger.py with *args*."""
    return subprocess.run([sys.executable, str(LEDGER), *args], capture_output=True, text=True, cwd=cwd)


def test_help_prints_usage_and_writes_nothing(tmp_path: Path) -> None:
    for arg in ("--help", "-h"):
        r = run(arg, cwd=tmp_path)
        assert r.returncode == 0, r.stderr
        assert "Usage: python3 ledger.py <debate-folder>" in r.stdout
    assert list(tmp_path.iterdir()) == []


def test_no_argument_prints_usage() -> None:
    r = run()
    assert r.returncode == 2
    assert "Usage:" in r.stderr


def test_a_folder_without_evidence_is_refused(tmp_path: Path) -> None:
    r = run(str(tmp_path))
    assert r.returncode == 2
    assert "not a debate folder" in r.stderr
    assert not (tmp_path / "ledger.md").exists()
