"""Building the HTML Report: the block of Evidence Requests the debate could not get.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts" / "report_html.py"

REPORT = "# Debate Report: test\n\n## 1. Motion and scope\n\nScope.\n\n## 2. Bottom line by Dimension\n\n### Cost\n\nText.\n"
HEADER = ("| ID | Priority | For | Status | Needed | Tried | Where | Effort | Fulfilled by |\n"
          "|---|---|---|---|---|---|---|---|---|\n")


def build(root: Path, *, state_rows: str | None = None, motion_language: str = "English",
          report_language: str | None = None) -> tuple[str, str]:
    """Build a minimal debate folder in ``root`` and its HTML Report; return (page, printed output)."""
    (root / "agent").mkdir()
    (root / "outputs").mkdir()
    (root / "agent" / "motion.md").write_text(f"**The bill should pass.**\n\nReport language: {motion_language}\n", encoding="utf-8")
    if state_rows is not None:
        (root / "agent" / "state.md").write_text(
            f"# Debate state\n\n## Evidence Requests\n\n{HEADER}{state_rows}\n## Log\n", encoding="utf-8")
    (root / "outputs" / "report.md").write_text(REPORT, encoding="utf-8")
    args = [sys.executable, str(SCRIPT), str(root)] + (["--lang", report_language] if report_language else [])
    if report_language:
        (root / "outputs" / f"report-{report_language}.md").write_text(REPORT, encoding="utf-8")
    completed = subprocess.run(args, capture_output=True, text=True, check=True)
    page = (root / "outputs" / f"report{'-' + report_language if report_language else ''}.html").read_text(encoding="utf-8")
    return page, completed.stdout


ROWS = ("| R-CON-C-2 | critical | CON-C-4 | open | Ministry costing of Arts 27-36 "
        "| memorandum and Fiscal Council analysis searched, nothing found | ZDIJZ request to the Ministry "
        "| freedom-of-information request (weeks) | |\n"
        "| R-PRO-D-3 + R-CON-D-4 | nice-to-have | PRO-D-23 | partial | household incidence | SURS tables | stat.si | browser (minutes) "
        "| evidence/files/web/surs-table.txt. Still missing: energy spending by income quintile. |\n"
        "| R-PRO-B-2 | nice-to-have | PRO-B-5 | fulfilled | tax rate | | | | evidence/files/web/rate.txt |\n")


def test_unmet_requests_are_listed_on_the_glance_tab(tmp_path: Path) -> None:
    page, printed = build(tmp_path, state_rows=ROWS)
    glance = page[page.index('id="panel-record"'):]
    block = glance[glance.index('id="requests"'):]
    for text in ("Evidence the debate could not get", "R-CON-C-2", "R-PRO-D-3", "R-CON-D-4", "CON-C-4",
                 "Ministry costing of Arts 27-36", "memorandum and Fiscal Council analysis searched, nothing found",
                 "ZDIJZ request to the Ministry", "freedom-of-information request (weeks)",
                 "energy spending by income quintile."):
        assert text in block
    assert block.index("R-CON-C-2") < block.index("R-PRO-D-3")  # open before partial
    assert "R-PRO-B-2" not in block  # fulfilled
    assert "surs-table.txt" not in block  # the cached path is not shown
    assert "REQUEST" not in printed


def test_every_request_met_says_so(tmp_path: Path) -> None:
    page, _ = build(tmp_path, state_rows="| R-PRO-B-2 | nice-to-have | PRO-B-5 | fulfilled | tax rate | | | | evidence/files/web/rate.txt |\n")
    assert "Every Evidence Request was met." in page


def test_no_state_file_builds_without_the_block(tmp_path: Path) -> None:
    page, printed = build(tmp_path, state_rows=None)
    assert 'id="requests"' not in page
    assert "REQUEST" not in printed


def test_state_file_without_a_requests_table_builds_without_the_block(tmp_path: Path) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "outputs").mkdir()
    (tmp_path / "agent" / "state.md").write_text("# Debate state\n\n## Log\n", encoding="utf-8")
    (tmp_path / "outputs" / "report.md").write_text(REPORT, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True, check=True)
    page = (tmp_path / "outputs" / "report.html").read_text(encoding="utf-8")
    assert 'id="requests"' not in page


def test_unknown_status_prints_a_request_problem(tmp_path: Path) -> None:
    _, printed = build(tmp_path, state_rows="| R-CON-A-9 | critical | CON-A-1 | waiting | x | | | | |\n")
    assert [line for line in printed.splitlines() if line.startswith("REQUEST")] == [
        "REQUEST R-CON-A-9: status 'waiting' is not one of open, partial, fulfilled, unavailable; shown as open"]


def test_slovenian_report_has_translated_labels(tmp_path: Path) -> None:
    page, _ = build(tmp_path, state_rows=ROWS, motion_language="Slovenian")
    assert "Dokazi, ki jih razprava ni dobila" in page
    assert "Evidence the debate could not get" not in page
