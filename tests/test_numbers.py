"""The NUMBER check (numcheck.py, run by report_html.py) on Report prose and figure values, and evidence.py calc.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import numcheck  # noqa: E402


def build_evidence_file(evidence_id: str, quote: str, *, context: str = "", result: str = "passed") -> str:
    audit = f"\n## Audit\n\n- Result: {result}\n- Quote found: yes\n- Supports: yes\n- Cherry-picked: no\n- Source Tier: A\n"
    context_section = f"## Context\n\nBefore:\n\n> {context}\n\n" if context else ""
    return f"---\nid: {evidence_id}\nadded_by: {evidence_id.split('-')[1]}\ntitle: T\npublisher: P\nurl: https://example.org/x\n---\n\n## Quote\n\n> {quote}\n\n{context_section}{audit}"


def is_number_in_quote(sentence: str, quote: str) -> bool:
    return numcheck.number_matches_pool(numcheck.find_numbers(sentence)[0], numcheck.find_numbers(quote, quantities_only=False))


def test_scale_words_and_conventions_are_read_across_languages() -> None:
    assert is_number_in_quote("EUR 1.2 billion", "SKUPAJ 1.195 mio EUR")
    assert is_number_in_quote("EUR 79 million", "79")  # a table headed "mio EUR"
    assert is_number_in_quote("36.83%", "znaša 36,83 %")
    assert is_number_in_quote("EUR 70,000", "do 70.000 eurov")
    assert is_number_in_quote("a loss of EUR 53 million", "−53")


def test_rounding_is_to_the_prose_precision_only() -> None:
    assert is_number_in_quote("about EUR 80 million", "79,6 mio")
    assert is_number_in_quote("8,167", "= 8167.04")
    assert not is_number_in_quote("EUR 80 million", "75 mio")
    assert is_number_in_quote("0.13%", "0.125")  # half rounds up, as writers round
    assert not is_number_in_quote("0.13%", "0.124")


def test_references_are_not_quantities() -> None:
    text = ("Under Art. 25 ZRLI, in U-I-79/25 (decided 6:3) on 1 March 2026, for 2024-25, 25. in 26. člen, "
            "see E-PRO-A-012 and para. 37 of Table 1.1")
    assert numcheck.find_numbers(text) == []


@pytest.fixture
def prose_evidence_folder(tmp_path: Path) -> Path:
    """An evidence folder holding E-CON-001."""
    (tmp_path / "E-CON-001.md").write_text(build_evidence_file("E-CON-001", "Strošek: 79,6 mio EUR.", context="Lani 12 %."), encoding="utf-8")
    return tmp_path


def test_each_sentence_is_checked_against_the_evidence_it_cites(prose_evidence_folder: Path) -> None:
    text = ("It costs EUR 80 million ([E-CON-001](../agent/evidence/E-CON-001.md)). Last year 12%, now 14% "
            "([E-CON-001](../agent/evidence/E-CON-001.md)).\n\nNobody says 99 here.\n"
            "| A 14% row | [E-CON-001](../agent/evidence/E-CON-001.md) |")
    assert numcheck.check_prose(text, "report.md", prose_evidence_folder) == [
        "NUMBER report.md:1: 14 is in none of E-CON-001", "NUMBER report.md:4: 14 is in none of E-CON-001"]


@pytest.fixture
def calc_folder(tmp_path: Path) -> Path:
    """A debate folder with E-CON-001, E-PRO-004 and a failed E-PRO-005."""
    evidence_folder = tmp_path / "evidence"
    evidence_folder.mkdir()
    (evidence_folder / "E-CON-001.md").write_text(build_evidence_file("E-CON-001", "Najvišja osnova znaša 5.159,12 eura."), encoding="utf-8")
    (evidence_folder / "E-PRO-004.md").write_text(build_evidence_file("E-PRO-004", "Stopnja za leto 2025 znaša 36,83 %."), encoding="utf-8")
    (evidence_folder / "E-PRO-005.md").write_text(build_evidence_file("E-PRO-005", "Znaša 99.", result="failed"), encoding="utf-8")
    return tmp_path


def _run_evidence(*args: str) -> subprocess.CompletedProcess[str]:
    """Run evidence.py with *args*."""
    return subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), *args], capture_output=True, text=True)


def _calc(folder: Path, formula: str, *, evidence_id: str = "E-PRO-006") -> subprocess.CompletedProcess[str]:
    """Run ``evidence.py calc`` for *formula*."""
    return _run_evidence("calc", str(folder), formula, "--id", evidence_id, "--added-by", "PRO", "--stage", "rebuttal",
                   "--title", "Gross wage at the cap", "--method", "Net base over one minus the rate.")


def test_a_calc_is_written_recomputed_and_counted_as_citing(calc_folder: Path) -> None:
    completed = _calc(calc_folder, "E-CON-001:5159.12 / (1 - E-PRO-004:36.83 / 100)")
    assert completed.returncode == 0, completed.stderr
    text = (calc_folder / "evidence" / "E-PRO-006.md").read_text(encoding="utf-8")
    assert "> 5159.12 / (1 - 36.83 / 100) = 8167.04" in text
    assert "inputs: E-CON-001, E-PRO-004" in text
    assert "- 5159.12 from E-CON-001 (Quote: …Najvišja osnova znaša 5.159,12 eura.…)" in text
    assert "| E-PRO-006 | recomputed |" in _run_evidence("verify", str(calc_folder), "E-PRO-006").stdout
    # the NUMBER check reads the calc's result, and its inputs
    assert numcheck.check_prose("About EUR 8,167 gross, from EUR 5,159.12 net (E-PRO-006).", "r.md",
                                calc_folder / "evidence") == []
    # an edited result no longer recomputes
    (calc_folder / "evidence" / "E-PRO-006.md").write_text(text.replace("result: 8167.04", "result: 8100"), encoding="utf-8")
    assert "differs: now 8167.04, file says 8100" in _run_evidence("verify", str(calc_folder), "E-PRO-006").stdout
    # ledger.py: the calc cites its inputs
    (calc_folder / "1-opening-pro.md").write_text("Cites E-PRO-006 and E-PRO-005.\n", encoding="utf-8")
    output = subprocess.run([sys.executable, str(SCRIPTS / "ledger.py"), str(calc_folder)], capture_output=True, text=True).stdout
    assert "UNCITED" not in output
    assert "| E-PRO-006 |" in (calc_folder / "ledger.md").read_text(encoding="utf-8").replace("[E-PRO-006](evidence/E-PRO-006.md)", "E-PRO-006")


def test_a_number_in_several_passages_needs_words_that_pick_one(calc_folder: Path) -> None:
    (calc_folder / "evidence" / "E-CON-002.md").write_text(build_evidence_file(
        "E-CON-002", "Za kapico 3 milijone € manj. Za mikro osnovo 4,5 milijona €. Za dvojno plačilo 3 milijone € manj."),
        encoding="utf-8")
    completed = _calc(calc_folder, "E-CON-002:3 + E-CON-002:3")
    assert "3 stands in 2 places in E-CON-002" in completed.stderr
    assert '--at "E-CON-002:3=<words next to it>"' in completed.stderr
    completed = _run_evidence("calc", str(calc_folder), "E-CON-002:3 + E-CON-002:3", "--id", "E-PRO-006", "--added-by", "PRO",
                "--stage", "rebuttal", "--title", "T", "--method", "M",
                "--at", "E-CON-002:3=Za kapico 3", "--at", "E-CON-002:3=Za dvojno plačilo 3")
    assert completed.returncode == 0, completed.stderr
    text = (calc_folder / "evidence" / "E-PRO-006.md").read_text(encoding="utf-8")
    assert "at: E-CON-002:3=Za kapico 3 | E-CON-002:3=Za dvojno plačilo 3" in text
    assert "- 3 from E-CON-002 (Quote: …Za kapico 3 milijone" in text
    assert re.search(r"- 3 from E-CON-002 \(Quote: ….*Za dvojno plačilo 3 milijone € manj\.…\)", text)
    assert "| E-PRO-006 | recomputed |" in _run_evidence("verify", str(calc_folder), "E-PRO-006").stdout
    completed = _run_evidence("calc", str(calc_folder), "E-CON-002:3 * 2", "--id", "E-PRO-007", "--added-by", "PRO", "--stage", "rebuttal",
                "--title", "T", "--method", "M", "--at", "E-CON-002:3=nowhere near")
    assert "3 is not in the Quote or Context of E-CON-002 near 'nowhere near'" in completed.stderr


def test_inputs_must_stand_in_their_evidence(calc_folder: Path) -> None:
    assert "36.8 is not in the Quote or Context of E-PRO-004" in _calc(calc_folder, "E-PRO-004:36.8 * 2").stderr
    assert "E-PRO-009 does not exist" in _calc(calc_folder, "E-PRO-009:1 + 1").stderr
    assert "E-PRO-005 failed the Audit" in _calc(calc_folder, "E-PRO-005:99 * 2").stderr
    assert "uses no Evidence" in _calc(calc_folder, "2 + 2").stderr
    assert "only numbers" in _calc(calc_folder, "E-PRO-004:36.83 + __import__('os').getpid()").stderr
    assert not (calc_folder / "evidence" / "E-PRO-006.md").exists()


@pytest.fixture
def figures_root(tmp_path: Path) -> Path:
    """A debate root with a motion, a report and E-CON-001, for report_html.py's figure check."""
    (tmp_path / "agent" / "evidence").mkdir(parents=True)
    (tmp_path / "outputs").mkdir()
    (tmp_path / "agent" / "motion.md").write_text("# Motion\n\n**The act should pass.**\n", encoding="utf-8")
    (tmp_path / "outputs" / "report.md").write_text("# Debate Report: The act\n\n## 1. Motion\n\nText.\n", encoding="utf-8")
    (tmp_path / "agent" / "evidence" / "E-CON-001.md").write_text(
        build_evidence_file("E-CON-001", "Strošek: 79,6 mio EUR, lani 183 mio EUR."), encoding="utf-8")
    return tmp_path


def _figure_problems(root: Path, *figures: dict[str, Any]) -> list[str]:  # Any: figures are JSON-shaped dicts, as written to figures.json
    """Write *figures* to figures.json, run report_html.py and return its FIGURE lines."""
    (root / "agent" / "figures.json").write_text(json.dumps({"figures": list(figures)}), encoding="utf-8")
    completed = subprocess.run([sys.executable, str(SCRIPTS / "report_html.py"), str(root)], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
    return [line for line in completed.stdout.splitlines() if line.startswith("FIGURE")]


def test_a_bar_value_must_be_in_its_evidence(figures_root: Path) -> None:
    cost_bar = {"id": "cost", "type": "bar", "title": "Cost", "unit": "EUR million", "categories": ["Now", "Then", "Never"],
           "series": [{"name": "Cost", "values": [80.0, 138, 0], "evidence": ["E-CON-001", "E-CON-001", "E-CON-001"]}]}
    assert _figure_problems(figures_root, cost_bar) == ["FIGURE cost: 138 is in none of E-CON-001"]  # a zero is not checked


def test_line_points_are_checked_and_a_rate_may_be_a_share(figures_root: Path) -> None:
    (figures_root / "agent" / "evidence" / "E-PRO-002.md").write_text(
        build_evidence_file("E-PRO-002", "Rate 36,83 %, share 0,25, base 17,9 tisoč EUR (Art. 64)."), encoding="utf-8")
    rate_line = {"id": "rate", "type": "line", "title": "Rate", "unit": "share of the wage",
            "series": [{"name": "Rate", "points": [[2025, 0.3683], [2026, 0.41], [2027, 0.0025]], "evidence": "E-PRO-002"}]}
    percent_bar = {"id": "pct", "type": "bar", "title": "Rate", "unit": "% of the wage", "categories": ["A", "B", "C"],
           "series": [{"name": "Rate", "values": [36.83, 25, 3683], "evidence": ["E-PRO-002"] * 3}]}
    # a scale word converts exactly; an amount is not a rate, so 6400 is not the "64" of Art. 64 times 100
    base_bar = {"id": "base", "type": "bar", "title": "Base", "unit": "EUR, corporate tax", "categories": ["Base", "Tax"],
           "series": [{"name": "Base", "values": [17900, 6400], "evidence": ["E-PRO-002", "E-PRO-002"]}]}
    assert _figure_problems(figures_root, rate_line, percent_bar, base_bar) == ["FIGURE rate: 0.41 is in none of E-PRO-002",
                                                    "FIGURE rate: 0.0025 is in none of E-PRO-002",
                                                    "FIGURE pct: 3683 is in none of E-PRO-002",
                                                    "FIGURE base: 6400 is in none of E-PRO-002"]


def _build_bar_figure(figure_id: str, value: float, note: str) -> dict[str, Any]:
    """A one-bar figure whose value *value* cites E-CON-001 and whose optional *note* may name a calc."""
    return {"id": figure_id, "type": "bar", "title": "Total", "unit": "EUR million",
            "categories": ["Both"], **({"note": note} if note else {}),
            "series": [{"name": "Total", "values": [value], "evidence": ["E-CON-001"]}]}


def test_a_computed_value_passes_through_a_calc_named_in_the_note_and_is_flagged_otherwise(figures_root: Path) -> None:
    for evidence_id, quote_found in (("E-CON-002", "yes"), ("E-CON-003", "no")):
        (figures_root / "agent" / "evidence" / f"{evidence_id}.md").write_text(
            f"---\nid: {evidence_id}\nadded_by: CON\nkind: calc\ntitle: Sum\npublisher: evidence.py calc\n"
            f"url: evidence/{evidence_id}.md\nresult: 262.6\n---\n\n## Quote\n\n> 79.6 + 183 + 12 = 262.6\n\n"
            f"## Audit\n\n- Quote found: {quote_found}\n- Supports: yes\n- Cherry-picked: no\n- Source Tier: A\n",
            encoding="utf-8")
    assert _figure_problems(figures_root,
                  _build_bar_figure("calc", 263, "The sum of the two (E-CON-002)."),
                  _build_bar_figure("input", 12, "The sum of the two (E-CON-002)."),  # only the calc's result counts
                  _build_bar_figure("failed", 263, "The sum of the two (E-CON-003)."),
                  _build_bar_figure("noted", 263, "Computed as the sum of the two."),
                  _build_bar_figure("typo", 236, "Estimates from the ministry."),
                  _build_bar_figure("bare", 236, "")) == [
        "FIGURE input: 12 is in none of E-CON-001",
        "FIGURE failed: E-CON-003 in its note failed the Audit",
        "FIGURE failed: 263 is in none of E-CON-001",
        "FIGURE noted: 263 is computed (see its note), in none of E-CON-001; "
        "name in note a calc that states it, or list this line in your reply",
        "FIGURE typo: 236 is in none of E-CON-001",
        "FIGURE bare: 236 is in none of E-CON-001"]


@pytest.fixture
def case_folder(tmp_path: Path) -> Path:
    """A debate folder with E-PRO-001, E-PRO-002 and E-PRO-003."""
    evidence_folder = tmp_path / "evidence"
    evidence_folder.mkdir()
    (evidence_folder / "E-PRO-001.md").write_text(build_evidence_file("E-PRO-001", "Zneska 75 in 25.795,6 eura."), encoding="utf-8")
    (evidence_folder / "E-PRO-002.md").write_text(build_evidence_file("E-PRO-002", "Stopnja je 12 %."), encoding="utf-8")
    (evidence_folder / "E-PRO-003.md").write_text(build_evidence_file("E-PRO-003", "x", result="passed").replace("x", "Skupaj 100."), encoding="utf-8")
    return tmp_path


def _run_numbers(folder: Path, text: str) -> subprocess.CompletedProcess[str]:
    """Write *text* as the opening case and run ``evidence.py numbers`` on it."""
    case = folder / "1-opening-pro.md"
    case.write_text(text, encoding="utf-8")
    return subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), "numbers", str(folder), str(case)],
                          capture_output=True, text=True)


def _claim(body: str, *, evidence_header: str = " · Evidence: E-PRO-001", claim_type: str = "Factual") -> str:
    """A case file with a factual claim (*body*) and a value claim."""
    return f"## Claims\n\n**PRO-1** · Dimension: Cost · Type: {claim_type}{evidence_header}\n{body}\n\n**PRO-2** · Dimension: Cost · Type: Value\nWe think 999 matters.\n"


def test_a_number_missing_from_the_header_evidence_is_reported_with_its_line(case_folder: Path) -> None:
    completed = _run_numbers(case_folder, _claim("Costs rose.\nIt is 80 euros."))
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "NUMBER 1-opening-pro.md:5: 80 is in none of E-PRO-001"


def test_a_number_in_the_header_evidence_or_a_body_citation_passes(case_folder: Path) -> None:
    assert _run_numbers(case_folder, _claim("It is 75 euros.")).stdout == ""
    completed = _run_numbers(case_folder, _claim("It is 12 percent ([E-PRO-002](x)).", evidence_header=""))
    assert completed.stdout == ""


def test_a_response_is_checked_and_a_value_claim_is_skipped(case_folder: Path) -> None:
    completed = _run_numbers(case_folder, "**Re CON-4** · Rebut · Evidence: E-PRO-001\nIt is 80.\n")
    assert "NUMBER 1-opening-pro.md:2: 80 is in none of E-PRO-001" in completed.stdout
    assert _run_numbers(case_folder, "**PRO-2** · Dimension: Cost · Type: Value\nWe think 999.\n").stdout == ""


def test_a_calc_result_is_accepted(case_folder: Path) -> None:
    calc = subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), "calc", str(case_folder), "E-PRO-001:75 + E-PRO-002:12",
                           "--id", "E-PRO-004", "--added-by", "PRO", "--stage", "opening", "--title", "T", "--method", "Sum."],
                          capture_output=True, text=True)
    assert calc.returncode == 0, calc.stderr
    completed = _run_numbers(case_folder, _claim("It is 87 euros.", evidence_header=" · Evidence: E-PRO-004"))
    assert completed.stdout == ""


def test_precision_stays_exact(case_folder: Path) -> None:
    printed = _run_numbers(case_folder, _claim("It is EUR 25,800 or 80."))
    assert "25,800, 80 are in none of E-PRO-001" in printed.stdout


def test_a_missing_file_is_a_usage_error(case_folder: Path) -> None:
    completed = subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), "numbers", str(case_folder), "nope.md"],
                       capture_output=True, text=True)
    assert completed.returncode != 0
