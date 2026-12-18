"""ledger.py on the command line: --help prints the usage, and a folder that isn't a debate is refused
before anything is written.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import subprocess
import sys
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts" / "ledger.py"


def run_ledger(*args: str, working_directory: str | Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run ledger.py with *args*."""
    return subprocess.run([sys.executable, str(LEDGER), *args], capture_output=True, text=True, cwd=working_directory)


def test_help_prints_usage_and_writes_nothing(tmp_path: Path) -> None:
    for flag in ("--help", "-h"):
        completed = run_ledger(flag, working_directory=tmp_path)
        assert completed.returncode == 0, completed.stderr
        assert "Usage: python3 ledger.py <debate-folder>" in completed.stdout
    assert list(tmp_path.iterdir()) == []


def test_no_argument_prints_usage() -> None:
    completed = run_ledger()
    assert completed.returncode == 2
    assert "Usage:" in completed.stderr


def test_a_folder_without_evidence_is_refused(tmp_path: Path) -> None:
    completed = run_ledger(str(tmp_path))
    assert completed.returncode == 2
    assert "not a debate folder" in completed.stderr
    assert not (tmp_path / "ledger.md").exists()
