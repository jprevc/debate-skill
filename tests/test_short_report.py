"""report_html.py --short: the Short Report is built from report-short.md, the Report and figures.json, and its
template rules are checked.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"


def group(match: re.Match[str] | None, group_number: int) -> str:
    assert match is not None
    return match.group(group_number)


def build_evidence_file(evidence_id: str, *, result: str = "passed", quote: str | None = None) -> str:
    return (f"---\nid: {evidence_id}\nadded_by: {evidence_id.split('-')[1]}\ntitle: Source of {evidence_id}\npublisher: Office\n"
            f"url: https://example.org/{evidence_id}\n---\n\n## Quote\n\n> {quote or f'Quote of {evidence_id}.'}\n\n## Audit\n\n"
            f"- Result: {result}\n- Quote found: yes\n- Supports: yes\n- Cherry-picked: no\n- Source Tier: A\n")


MOTION = """# Motion

**The act should enter into force.**

## Scope

- Report language: English

## Dimensions

1. **Tax bands**: …
2. **Cost**: …
"""

REPORT = """# Debate Report: Should the act enter into force?

## 1. Motion and scope

The Motion.

## 2. Bottom line by Dimension

### Tax bands

The act replaces the flat rate with three bands.

**Settled**:

- Nobody pays more ([E-PRO-001](../agent/evidence/E-PRO-001.md)).

**Open questions**:

- **How many filers are affected?** · Status: unsettled — no count exists.
- **Does anyone pay more?** · Status: settled — both Sides accept no one does.

**Depends on your values**:

- If you weigh simplicity over fairness, the Evidence favors Con, because …

### Cost

**Settled**:

- It costs EUR 80 million a year ([E-CON-001](../agent/evidence/E-CON-001.md)).

**Open questions**:

- **Is the cost lasting?** · Status: leaning Con — the Fiscal Council says so.

## 3. Strength of each case

Text.
"""

SHORT = """# Debate Report: Should the act enter into force?

A one-page account of the debate.

1 December 2026 · short report

## At a glance <!-- glance -->

- **What the vote is on**: One act — Three tax bands replace a flat rate.
- **What it costs**: ≈ EUR 80 m a year — The Fiscal Council's estimate ([E-CON-001](../agent/evidence/E-CON-001.md)).
- **What a No keeps**: The flat rate — Nothing changes.
- **Who gains**: Top earners — Most of the relief goes to them.

## What it costs <!-- figures -->

The estimates differ.

### cost

**Pro**: We count the one-off part separately.

**Con**: Even the lasting part is large ([E-CON-001](../agent/evidence/E-CON-001.md)).

**Dimension**: Cost

## Where each case is stronger <!-- strength -->

What the Judge found.

**Pro**:

- **Who pays more**: nobody does.

**Con**:

- **Cost**: it is lasting.

Fine print.

## Dimension by Dimension <!-- dimensions -->

Each card shows both Sides.

### Tax bands

**Scale**: FC 79 · MoF 53 · EUR million a year

**Changes**: Three bands replace a flat rate.

**Key fact**: Nobody pays more ([E-PRO-001](../agent/evidence/E-PRO-001.md)).

**Pro**: The tax rises smoothly with income.

**Con**: The relief goes to one filer in five.

**Key question**: How many filers are affected? · Status: unsettled — no count exists.

**Pro concedes**:

- The count is unknown.

**Con concedes**:

- none

**Exchange**:

- **Pro · Opening**: Under current law the tax jumps; we smooth it ([E-PRO-001](../agent/evidence/E-PRO-001.md)).
- **Con · Opening**: The filers affected chose to exceed the limits.

## Depends on your values <!-- values -->

What turns on priorities.

| If you weigh more …, Pro is closer | Area | If you weigh more …, Con is closer |
|---|---|---|
| smooth taxes | Tax bands | simple taxes |

## What we don't know <!-- unknowns -->

Missing data.

1. **How many filers**: would settle the first question.
"""

FIGURES = {"figures": [{"id": "cost", "dimension": "Cost", "type": "bar", "title": "Cost estimates", "unit": "EUR million",
                        "categories": ["Ministry", "Fiscal Council"],
                        "series": [{"name": "Estimate", "values": [53, 80], "evidence": ["E-PRO-001", "E-CON-001"]}],
                        "pins": [{"side": "con", "at": "Fiscal Council"}], "emphasis": ["Fiscal Council"]}]}


@dataclass(frozen=True)
class Site:
    """A debate folder laid out for report_html.py: its root and the Short Report source."""

    root: Path
    short: Path


@pytest.fixture
def site(tmp_path: Path) -> Site:
    """A debate folder with a motion, three Evidence files, figures, the Report and the Short Report."""
    agent, outputs_folder = tmp_path / "agent", tmp_path / "outputs"
    (agent / "evidence").mkdir(parents=True)
    outputs_folder.mkdir()
    (agent / "motion.md").write_text(MOTION, encoding="utf-8")
    (agent / "evidence" / "E-PRO-001.md").write_text(
        build_evidence_file("E-PRO-001", quote="Ministrstvo ocenjuje 53 mio EUR."), encoding="utf-8")
    (agent / "evidence" / "E-CON-001.md").write_text(
        build_evidence_file("E-CON-001", quote="Ocena: 79,6 mio EUR na leto."), encoding="utf-8")
    (agent / "evidence" / "E-CON-002.md").write_text(build_evidence_file("E-CON-002", result="failed"), encoding="utf-8")
    (agent / "figures.json").write_text(json.dumps(FIGURES), encoding="utf-8")
    (outputs_folder / "report.md").write_text(REPORT, encoding="utf-8")
    short = outputs_folder / "report-short.md"
    short.write_text(SHORT, encoding="utf-8")
    return Site(tmp_path, short)


def _run_short_report(site: Site, *extra: str) -> str:
    """Run report_html.py --short on the site and return its stdout."""
    completed = subprocess.run([sys.executable, str(SCRIPTS / "report_html.py"), str(site.root), "--short", *extra],
                       capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def _page(site: Site, *, name: str = "report-short.html") -> str:
    """The text of the built page `name`."""
    return (site.root / "outputs" / name).read_text(encoding="utf-8")


def test_a_template_page_builds_without_problems(site: Site) -> None:
    printed = _run_short_report(site)
    assert printed.strip().splitlines() == ["report-short.html written: 1 figures, 2 Evidence embedded"]
    page = _page(site)
    assert "<h1>Should the act enter into force?</h1>" in page  # the Report's heading, without its prefix
    assert '<article class="m" id="d-tax-bands">' in page
    assert 'id="d-cost"' in page  # the Dimension attached to the figures section gets an anchor
    assert "≈&nbsp;EUR&nbsp;80&nbsp;m a year" in page


def test_the_detail_panel_repeats_the_report_word_for_word_and_links_to_it(site: Site) -> None:
    _run_short_report(site)
    card = group(re.search(r'<article class="m" id="d-tax-bands">(.*?)</article>', _page(site), re.S), 1)
    assert "Nobody pays more" in card
    assert "If you weigh simplicity over fairness" in card
    assert '<a href="report.html#dim-tax-bands">' in card
    assert 'class="bub za"><span class="who">Pro · Opening</span>' in card
    assert "report.html#conf-" not in card  # no confrontation.md, so no link to its tab


def test_open_questions_are_counted_by_status_and_decided_ones_are_named(site: Site) -> None:
    _run_short_report(site)
    page = _page(site)
    assert "Status of the 3 open questions" in page
    assert '<a href="#d-tax-bands">Does anyone pay more?</a>' in page
    assert '<a href="#d-cost">Is the cost lasting?</a>' in page


def test_pins_and_figure_data_reach_the_page(site: Site) -> None:
    _run_short_report(site)
    figure_data = json.loads(group(re.search(r'id="figdata">(.*?)</script>', _page(site), re.S), 1))
    assert figure_data["cost"]["pins"] == [{"side": "CON", "n": "2", "at": "Fiscal Council"}]
    assert '<div class="note proti"><span class="pin" aria-hidden="true">2</span>' in _page(site)


def test_template_breaks_are_reported(site: Site) -> None:
    broken_short = (SHORT.replace("### Tax bands", "### Tax brackets")
           .replace("**Con**: The relief goes to one filer in five.", "")
           .replace("**Pro**: The tax rises smoothly with income.",
                    "**Pro**: " + "The tax rises smoothly with income and nobody pays more than before. " * 3)
           .replace("Nobody pays more ([E-PRO-001]", "Nobody pays more ([E-CON-002]")
           .replace('"Fiscal Council"', "x"))
    site.short.write_text(broken_short, encoding="utf-8")
    changed_figures = json.loads(json.dumps(FIGURES))
    changed_figures["figures"][0]["pins"] = [{"side": "con", "at": "Nowhere"}]
    (site.root / "agent" / "figures.json").write_text(json.dumps(changed_figures), encoding="utf-8")
    printed = _run_short_report(site)
    assert "SHORT card 'Tax brackets': not a '### ' heading in Section 2 of report.md" in printed
    assert "SHORT: Dimension 'Tax bands' has no card" in printed
    assert "SHORT card 'Tax brackets': no **Con**" in printed
    assert "SHORT: E-CON-002 failed the Audit" in printed
    assert "SHORT figure 'cost': pin at 'Nowhere' is not one of its categories" in printed


def test_unbalanced_sides_are_reported(site: Site) -> None:
    site.short.write_text(SHORT.replace("**Pro**: The tax rises smoothly with income.",
                                        "**Pro**: " + "The tax rises smoothly with income for everyone. " * 4), encoding="utf-8")
    assert "BALANCE card 'Tax bands': Pro 32 words, Con 8 words" in _run_short_report(site)


def test_a_translation_must_mirror_the_original(site: Site) -> None:
    slovenian_short = (SHORT.replace("**Pro**:", "**Za**:").replace("**Con**:", "**Proti**:")
          .replace("- **Con · Opening**: The filers affected chose to exceed the limits.",
                   "- **Proti · Uvodni nastop**: Prizadeti so mejo presegli sami [E-CON-001](../agent/evidence/E-CON-001.md)."))
    (site.root / "outputs" / "report-short-sl.md").write_text(slovenian_short, encoding="utf-8")
    (site.root / "outputs" / "report-sl.md").write_text(REPORT, encoding="utf-8")
    printed = _run_short_report(site, "--lang", "sl")
    assert "SHORT report-short-sl.md: card 1 cites E-CON-001 differently from report-short.md" in printed
    assert '<html lang="sl">' in _page(site, name="report-short-sl.html")
