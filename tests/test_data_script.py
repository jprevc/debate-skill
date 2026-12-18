"""evidence.py data: a pinned statistics script, run with uv, cached as one row per line and re-run by verify.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import evidence  # noqa: E402

HEAD = '# /// script\n# requires-python = ">=3.12"\n# dependencies = [{deps}]\n# ///\n'
BODY = ('import json\n'
        'rows = [{"geo": "SI", "year": 2023, "value": 3.7}, {"geo": "SI", "year": 2024, "value": 3.0}]\n'
        'print("chatter from a library")\n'
        'print(json.dumps({"title": "Unemployment", "url": "https://example.org/une", "rows": rows}))\n')


def run_evidence(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), *args], capture_output=True, text=True)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """An agent folder with an empty evidence directory."""
    (tmp_path / "agent" / "evidence").mkdir(parents=True)
    return tmp_path / "agent"


@pytest.fixture
def script(tmp_path: Path) -> Path:
    """Where a test writes its data script."""
    return tmp_path / "une-si.py"


def test_rows_are_cached_one_per_line_and_quoted_and_verified(folder: Path, script: Path) -> None:
    script.write_text(HEAD.format(deps="") + BODY, encoding="utf-8")
    completed = run_evidence("data", str(folder), str(script))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    cached = folder / "evidence" / "files" / "data" / "une-si.txt"
    assert cached.read_text(encoding="utf-8").splitlines() == [
        "geo | year | value", "geo: SI | year: 2023 | value: 3.7", "geo: SI | year: 2024 | value: 3"]
    assert cached.with_suffix(".py").exists()
    completed = run_evidence("quote", str(folder), str(cached), "2-2", "--id", "E-PRO-001", "--added-by", "PRO",
            "--stage", "opening", "--title", "t", "--publisher", "p", "--language", "en")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "url: https://example.org/une" in (folder / "evidence" / "E-PRO-001.md").read_text()
    completed = run_evidence("verify", str(folder), "--live")
    assert "| E-PRO-001 | exact | exact | re-ran script |" in completed.stdout


def test_a_loose_pin_is_refused(folder: Path, script: Path) -> None:
    script.write_text(HEAD.format(deps='"sistat>=0.2"') + BODY, encoding="utf-8")
    completed = run_evidence("data", str(folder), str(script))
    assert completed.returncode != 0
    assert "pin every dependency" in completed.stdout + completed.stderr


def test_output_without_a_url_is_refused(folder: Path, script: Path) -> None:
    script.write_text(HEAD.format(deps="") + BODY.replace('"url": "https://example.org/une", ', ""),
                      encoding="utf-8")
    completed = run_evidence("data", str(folder), str(script))
    assert completed.returncode != 0
    assert "'url'" in completed.stdout


def test_dependencies_are_read_from_the_script_block() -> None:
    assert evidence._script_dependencies(HEAD.format(deps='"sistat==0.2.0", "pandas==2.3.3"')) == [
        "sistat==0.2.0", "pandas==2.3.3"]
    assert evidence._script_dependencies("import json\n") is None


def test_missing_values_are_empty_and_columns_unioned() -> None:
    assert evidence._data_rows([{"a": 1.0, "b": float("nan")}, {"a": 2.5, "c": None}]) == [
        "a | b | c", "a: 1 | b:  | c: ", "a: 2.5 | b:  | c: "]
