"""ledger.py and a revised debate: Evidence that only an archived case file in agent/history/<N>/ cites
is still cited (the earlier Report links to it), and archived files are not checked as live case files.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"
LEDGER = SCRIPTS / "ledger.py"
sys.path.insert(0, str(SCRIPTS))
import evidence  # noqa: E402

EVIDENCE_FILE_TEXT = "---\nadded_by: PRO\ntitle: t\npublisher: p\n---\n\n## Quote\n\nq\n"


def test_archived_citations_count_and_archived_files_are_not_checked(tmp_path: Path) -> None:
    agent = tmp_path / "agent"
    (agent / "evidence").mkdir(parents=True)
    (agent / "history" / "1").mkdir(parents=True)
    (agent / "evidence" / "E-PRO-001.md").write_text(EVIDENCE_FILE_TEXT, encoding="utf-8")
    (agent / "evidence" / "E-PRO-002.md").write_text(EVIDENCE_FILE_TEXT, encoding="utf-8")
    # an archived rejoinder, missing every required section: it must not be checked
    (agent / "history" / "1" / "4-rejoinder-pro.md").write_text("cites E-PRO-002\n", encoding="utf-8")
    (agent / "1-opening-pro.md").write_text(
        "## Summary\n## Arguments the user has heard\n## Proposed Dimensions\n## Evidence Requests\n"
        "**PRO-1** · Dimension: Cost · Type: Factual · Evidence: E-PRO-001\nx\n", encoding="utf-8")
    output = subprocess.run([sys.executable, str(LEDGER), str(agent)], capture_output=True, text=True).stdout
    assert "UNCITED" not in output
    assert "history" not in output.replace("ledger.md written", "")
    assert "history/1/4-rejoinder-pro" in (agent / "ledger.md").read_text(encoding="utf-8")


def test_a_source_many_evidence_quote_is_downloaded_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "evidence").mkdir()
    for number, quote in (("001", "alpha beta"), ("002", "gamma delta")):
        (tmp_path / "evidence" / f"E-PRO-{number}.md").write_text(
            f"---\nurl: https://example.org/a\n---\n\n## Quote\n\n> {quote}\n", encoding="utf-8")
    page = (b"<html><body><p>alpha beta</p><p>gamma delta</p></body></html>", "text/html", False)
    with mock.patch.object(evidence, "_download", return_value=page) as get_mock:
        evidence.cmd_verify(mock.Mock(folder=str(tmp_path), ids=[], live=True))
    output = capsys.readouterr().out
    assert get_mock.call_count == 1
    assert "| E-PRO-001 | — | exact |" in output
    assert "| E-PRO-002 | — | exact |" in output
