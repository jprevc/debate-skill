#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["markdown==3.7", "pytest==9.2.0"]
# ///
"""Tests for skills/debate/scripts/report_html.py. Run: uv run --script tests/test_report_html.py"""
import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/debate/scripts"))
import report_html  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_state() -> Iterator[None]:
    report_html.problems.clear()
    report_html.UI = report_html.STRINGS["en"]
    yield
    report_html.problems.clear()
    report_html.UI = report_html.STRINGS["en"]


def build_report_text(settled_label: str, open_label: str, value_label: str, block_items: tuple[Sequence[str], Sequence[str], Sequence[str]]) -> str:
    """A minimal Report whose one Dimension uses the given block labels."""
    settled_items, open_items, value_items = block_items
    return (
        "# Report\n\n## 1. The Motion\n\ntext\n\n## 2. Bottom line by Dimension\n\n### Public finances\n\n"
        f"**{settled_label}**:\n\n" + "".join(f"- {item}\n" for item in settled_items) + "\n"
        f"**{open_label}**:\n\n" + "".join(f"- {item}\n" for item in open_items) + "\n"
        f"**{value_label}**:\n\n" + "".join(f"- {item}\n" for item in value_items) + "\n"
        "## 3. Strength of each case\n\n| | Pro | Con |\n"
    )


EN_ITEMS = (
    ["Fact one", "Fact two"],
    ["**Does it cost more?** · Status: leaning Pro — the estimate shows", "**Is it legal?** · Status: unsettled — no ruling"],
    ["If you weigh speed over oversight, the Evidence favors Pro, because …"],
)
SL_ITEMS = (
    ["Dejstvo ena", "Dejstvo dve"],
    ["**Ali stane več?** · Stanje: v prid strani Za — ocena kaže", "**Ali je zakonito?** · Stanje: nerazrešeno — ni sodbe"],
    ["Če dajete prednost hitrosti pred nadzorom, dokazi govorijo v prid strani Za, ker …"],
)
EXPECTED: list[report_html.Crux] = [{"dim": "Public finances", "settled": 2, "factual": ["leaning Pro", "unsettled"], "value": 1}]


@pytest.mark.parametrize("labels,block_items", [
    (("Settled", "Open questions", "Depends on your values"), EN_ITEMS),
    (("Ugotovljeno", "Odprta vprašanja", "Odvisno od vaših vrednot"), SL_ITEMS),
    (("Settled", "Factual Cruxes", "Value Cruxes"), EN_ITEMS),
    (("Ugotovljeno", "Dejstvena ključna vprašanja", "Vrednostna ključna vprašanja"), SL_ITEMS),
], ids=["new-en", "new-sl", "legacy-en", "legacy-sl"])
def test_crux_map_reads_new_and_legacy_labels(labels: tuple[str, str, str], block_items: tuple[Sequence[str], Sequence[str], Sequence[str]]) -> None:
    assert report_html.crux_map(build_report_text(*labels, block_items)) == EXPECTED
    assert report_html.problems == []


def test_open_question_without_status_is_a_problem() -> None:
    text = build_report_text("Settled", "Open questions", "Depends on your values", (["Fact"], ["**Unmarked?** — no status"], []))
    report_html.crux_map(text)
    assert report_html.problems == ["STATUS Public finances: Open Question without '· Status: …' — **Unmarked?** — no status"]


@pytest.mark.parametrize("language,headers,tooltip", [
    ("en", ["Open questions", "Depends on your values"], "value question"),
    ("sl", ["Odprta vprašanja", "Odvisno od vaših vrednot"], "vrednostno vprašanje"),
])
def test_crux_map_html_uses_new_wording(language: str, headers: list[str], tooltip: str) -> None:
    report_html.UI = report_html.STRINGS[language]
    charts_html = report_html.record_charts({}, {}, {"PRO": 0, "CON": 0}, EXPECTED, {})
    for header in headers:
        assert f"<th>{header}</th>" in charts_html
    assert f'data-tip="{tooltip}"' in charts_html
    for legacy_wording in ("Factual Cruxes", "Value Cruxes", "Dejstvena ključna", "Vrednostna ključna", "value crux"):
        assert legacy_wording not in charts_html


FIGURE_HTML = '<figure class="fig">CHART</figure>'

REPORT_WITH_LEAD = """# Debate Report: Should the act enter into force?

## 1. Motion and scope

The Motion.

## 2. Bottom line by Dimension

### Tax bands

The act replaces the flat 80% expense rate with three bands, per [E-PRIMARY-001](../agent/evidence/E-PRIMARY-001.md).

**Settled**:

- One settled fact.

**Factual Cruxes**:

- **Does it cost more?** · Status: leaning Con — the estimates differ.

**Value Cruxes**:

- If you weigh simplicity over fairness, the Evidence favors Con, because …

## 3. Strength of each case

Text.
"""


def test_lead_paragraph_is_marked_and_sits_above_the_dimensions_figures() -> None:
    body = report_html.render_body(REPORT_WITH_LEAD, {"Tax bands": [FIGURE_HTML]})
    heading_position = body.index('<section class="dim" id="dim-tax-bands"><h3>')
    lead_position = body.index('<p class="lede">The act replaces')
    figure_position = body.index(FIGURE_HTML)
    settled_position = body.index('<strong class="blabel">Settled</strong>')
    assert heading_position < lead_position < figure_position < settled_position


REPORT_WITHOUT_LEAD = REPORT_WITH_LEAD.replace(
    "The act replaces the flat 80% expense rate with three bands, per [E-PRIMARY-001](../agent/evidence/E-PRIMARY-001.md).\n\n", "")


def test_older_report_without_lead_keeps_figures_directly_under_the_heading() -> None:
    body = report_html.render_body(REPORT_WITHOUT_LEAD, {"Tax bands": [FIGURE_HTML]})
    assert f'<span class="dnum">2.1</span> Tax bands</h3>{FIGURE_HTML}' in body
    assert 'class="lede"' not in body


SLOVENIAN_DIMENSION = """## 2. Spodnja črta po dimenzijah

### Davčni razredi

**Ugotovljeno**:

- Eno dejstvo.
"""


def test_lead_paragraph_without_a_blank_line_before_settled_still_stays_apart_from_the_label() -> None:
    report = REPORT_WITH_LEAD.replace("E-PRIMARY-001.md).\n\n**Settled**", "E-PRIMARY-001.md).\n**Settled**")
    body = report_html.render_body(report, {"Tax bands": [FIGURE_HTML]})
    lead_end = body.index("</p>", body.index('<p class="lede">'))
    assert lead_end < body.index(FIGURE_HTML) < body.index('<strong class="blabel">Settled</strong>')


def test_a_slovenian_label_is_never_taken_for_a_lead_paragraph() -> None:
    body = report_html.render_body(SLOVENIAN_DIMENSION, {})
    assert 'class="lede"' not in body


def test_paragraphs_outside_section_2_are_not_lead_paragraphs() -> None:
    report = REPORT_WITH_LEAD + "\n### A subheading in section 3\n\nPlain text.\n"
    body = report_html.render_body(report, {})
    assert body.count('class="lede"') == 1


def test_lead_paragraph_does_not_change_crux_counts_or_raise_problems() -> None:
    report_html.problems.clear()
    expected = [{"dim": "Tax bands", "settled": 1, "factual": ["leaning Con"], "value": 1}]
    assert report_html.crux_map(REPORT_WITH_LEAD) == expected
    assert report_html.crux_map(REPORT_WITHOUT_LEAD) == expected
    assert report_html.problems == []



SCRIPT = Path(__file__).resolve().parent.parent / "skills/debate/scripts/report_html.py"


def run_report_script(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Runs report_html.py with the given command line from an empty folder and returns the finished process."""
    return subprocess.run([sys.executable, str(SCRIPT), *arguments], cwd=tmp_path, capture_output=True, text=True, check=False)


@pytest.mark.parametrize("arguments", [["--help"], ["--short", "--help"]])
def test_help_prints_the_description_and_every_option(tmp_path: Path, arguments: Iterable[str]) -> None:
    completed = run_report_script(tmp_path, *arguments)
    assert completed.returncode == 0, completed.stderr
    assert "Build report.html from a finished debate folder." in completed.stdout
    for option in ("folder", "--lang", "--short"):
        assert option in completed.stdout
    assert "missing in" not in completed.stdout
    assert not (tmp_path / "--help").exists()


@pytest.mark.parametrize("arguments", [[], ["--short"], [".", "--lang"]])
def test_a_bad_command_line_is_an_argparse_error(tmp_path: Path, arguments: Iterable[str]) -> None:
    completed = run_report_script(tmp_path, *arguments)
    assert completed.returncode == 2
    assert "error:" in completed.stderr
    assert "Traceback" not in completed.stderr


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
