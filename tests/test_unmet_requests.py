"""The Evidence Requests table in state.md, read into the unmet requests the HTML Report lists.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"))
import report_html  # noqa: E402

HEADER = ("| ID | Priority | For | Status | Needed | Tried | Where | Effort | Fulfilled by |\n"
          "|---|---|---|---|---|---|---|---|---|\n")


def build_state_text(rows: str, *, header: str = HEADER) -> str:
    return f"# Debate state\n\n## Evidence Requests\n\n{header}{rows}\n<!-- comment -->\n\n## Log\n\n- something\n"


def read_unmet_requests(text: str) -> list[report_html.Request]:
    result = report_html.unmet_requests(text)
    assert result is not None
    return result


@pytest.fixture(autouse=True)
def _clear_problems() -> None:
    """Start every test with no recorded report problems."""
    report_html.problems.clear()


def test_open_request_is_listed_with_every_field() -> None:
    text = build_state_text("| R-CON-C-2 | nice-to-have | CON-C-4, CON-C-3 | open | Ministry costing of Arts 27-36 "
                 "| not in the bill materials; memorandum, Fiscal Council analysis (keyword search) "
                 "| ZDIJZ request to the Ministry of Health | freedom-of-information request (weeks) | |\n")
    [request] = read_unmet_requests(text)
    assert request["ids"] == ["R-CON-C-2"]
    assert request["priority"] == "nice-to-have"
    assert request["for"] == "CON-C-4, CON-C-3"
    assert request["status"] == "open"
    assert request["needed"] == "Ministry costing of Arts 27-36"
    assert request["tried"] == "not in the bill materials; memorandum, Fiscal Council analysis (keyword search)"
    assert request["where"] == "ZDIJZ request to the Ministry of Health"
    assert request["effort"] == "freedom-of-information request (weeks)"
    assert request["missing"] == ""
    assert report_html.problems == []


def test_fulfilled_requests_are_left_out() -> None:
    text = build_state_text("| R-PRO-B-2 | nice-to-have | PRO-B-5 | fulfilled | rate | | | | evidence/files/web/a.txt |\n"
                 "| R-CON-A-2 | nice-to-have | CON-A-12 | open | split | | | | |\n")
    assert [request["ids"] for request in read_unmet_requests(text)] == [["R-CON-A-2"]]


def test_partial_request_shows_what_is_still_missing() -> None:
    text = build_state_text("| R-PRO-D-3 | nice-to-have | PRO-D-23 | partial | incidence | | | "
                 "| evidence/files/web/surs.txt (SURS table). Still missing: energy spending by quintile. |\n")
    [request] = read_unmet_requests(text)
    assert request["status"] == "partial"
    assert request["missing"] == "energy spending by quintile."


def test_old_fulfilled_partial_spelling_reads_as_partial() -> None:
    text = build_state_text("| R-PRO-A-2 | nice-to-have | PRO-A-16 | fulfilled (partial; recorded in Stage 2) | pass-through "
                 "| | | | evidence/files/web/gov.txt (VAT effect not separated). |\n")
    [request] = read_unmet_requests(text)
    assert request["status"] == "partial"
    assert request["missing"] == ""
    assert report_html.problems == []


def test_merged_request_lists_every_id() -> None:
    text = build_state_text("| R-PRO-B-1 + R-CON-B-2 | nice-to-have | PRO-B-10 | open | count | | | | |\n"
                 "| R-PRO-A-1 + R-CON-D-1 + R-PRO-D-2 (merged) | nice-to-have | PRO-A-3 | open | filers | | | | |\n")
    assert [request["ids"] for request in read_unmet_requests(text)] == [["R-PRO-B-1", "R-CON-B-2"],
                                               ["R-PRO-A-1", "R-CON-D-1", "R-PRO-D-2"]]


def test_unknown_status_is_shown_as_open_with_a_problem_line() -> None:
    text = build_state_text("| R-CON-A-9 | critical | CON-A-1 | waiting | x | | | | |\n")
    [request] = read_unmet_requests(text)
    assert request["status"] == "open"
    assert len(report_html.problems) == 1
    assert report_html.problems[0].startswith("REQUEST R-CON-A-9")


def test_listed_by_status_then_critical_first() -> None:
    text = build_state_text("| R-1 | nice-to-have | P-1 | partial | a | | | | |\n"
                 "| R-2 | nice-to-have | P-2 | open | b | | | | |\n"
                 "| R-3 | critical | P-3 | unavailable | c | | | | |\n"
                 "| R-4 | critical | P-4 | partial | d | | | | |\n"
                 "| R-5 | critical | P-5 | open | e | | | | |\n")
    assert [request["ids"][0] for request in read_unmet_requests(text)] == ["R-5", "R-2", "R-3", "R-4", "R-1"]


def test_old_table_without_the_new_columns_still_reads() -> None:
    old_header = "| ID | Priority | For | Status | Fulfilled by |\n|---|---|---|---|---|\n"
    text = build_state_text("| R-CON-A-2 | nice-to-have | CON-A-12 | open | |\n", header=old_header)
    [request] = read_unmet_requests(text)
    assert (request["ids"], request["for"], request["status"]) == (["R-CON-A-2"], "CON-A-12", "open")
    assert (request["needed"], request["tried"], request["where"], request["effort"]) == ("", "", "", "")


def test_no_table_is_not_the_same_as_every_request_met() -> None:
    assert report_html.unmet_requests("# Debate state\n\n## Log\n") is None
    assert read_unmet_requests(build_state_text("")) == []


def test_status_is_read_by_its_leading_word_in_any_case() -> None:
    text = build_state_text("| R-1 | nice-to-have | P-1 | Fulfilled | a | | | | e.txt |\n"
                 "| R-2 | critical | P-2 | unavailable (user declined) | b | | | | |\n"
                 "| R-3 | nice-to-have | P-3 | Partial | c | | | | |\n")
    assert [(request["ids"][0], request["status"]) for request in read_unmet_requests(text)] == [("R-2", "unavailable"), ("R-3", "partial")]
    assert report_html.problems == []

