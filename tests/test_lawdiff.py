"""evidence.py lawdiff: a bill's amending articles lined up with the consolidated law they amend, before and after.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"

# A consolidated law as a rendered PIS page caches it: one paragraph per line, with site noise around the articles
# and the amending acts' own provisions after the last article.
LAW = """Skoči do osrednje vsebine
ZAKO9999
ZAKON o pokojninah (ZPok-2)
I. SPLOŠNE DOLOČBE
1. člen
(vsebina)
Ta zakon ureja pokojnine.
2. člen
Sodna praksa Vrhovnega sodišča
(najnižja pokojnina)
Opomba: Spremenjeni 2. člen se uporablja od 1. januarja 2025.
(1) Najnižja pokojnina znaša 500 eurov.
(2) Zavarovancu, ki uveljavi predčasne ali starostne pokojnine, se pokojnina usklajuje.
(3) Znesek se usklajuje:
- januarja in
- julija.
(4) Podatke sporoči zavod.
II. POSEBNE DOLOČBE
3. člen
(delna pokojnina)
(1) Delno pokojnino lahko dobi, kdor dela ali starostne ure ali starostne dni.
(2) Delna pokojnina znaša polovico.
3.a člen
(izplačilo dela pokojnine)
Zavarovancu se izplača 40 % pokojnine.
4. člen
(stopnja)
Stopnja znaša 25 % in se šteje kot dokončni davek.
2020-01-2448Zakon o spremembah Zakona o pokojninah (ZPok-2A)139/20
PREHODNE IN KONČNE DOLOČBE
2. člen
Ta zakon začne veljati naslednji dan.
"""

# A bill as `import` caches its PDF: headings run into the paragraph before, and paragraphs break mid-sentence.
BILL = """ZAKON
O UKREPIH (ZUK)
PRVI DEL
1. člen
(vsebina)
S tem zakonom se spreminja Zakon o pokojninah.
DRUGI DEL
1. ZAKON O POKOJNINAH
2. člen
V Zakonu o pokojninah (Uradni list RS, št. 1/20 – uradno prečiščeno besedilo in 2/21 – odl. US) se 2. člen spremeni tako, da se glasi:
»2. člen
(najnižja pokojnina)
(1) Najnižja pokojnina znaša 600 eurov. (2) Zavarovancu se pokojnina usklajuje.
(3) Znesek se usklajuje januarja.«.
3. člen
3.a člen se črta.
4. člen
Za 3.a členom se doda nov 3.b člen, ki se glasi:
»3.b člen
(dvojni status)
(1) Zavarovanec ima hkrati dva statusa. (2) Izplača se mu 100 % pokojnine.«. 2. ZAKON O DAVKIH
5. člen
V Zakonu o davkih (Uradni list RS, št. 9/09) se 7. člen črta.
TRETJI DEL
6. člen
(prehodna določba)
Spremenjeni 2. člen ZPok-2 se uporablja od 1. januarja 2027.
"""


LAW_CITATION = "V Zakonu o pokojninah (Uradni list RS, št. 1/20 in 2/21 – odl. US) se"


def build_bill(*articles: str) -> str:
    """A bill whose 2., 3. … člen are the given amending texts (the first one cites the law with CITE)."""
    body = "\n".join(f"{number}. člen\n{text}" for number, text in enumerate(articles, 2))
    return f"ZAKON O UKREPIH (ZUK)\n1. ZAKON O POKOJNINAH\n{body}\n"


@dataclass(frozen=True)
class Case:
    """The paths of one lawdiff case: the agent folder, the cached consolidated law and the cached bill."""

    folder: Path
    law: Path
    bill: Path


@pytest.fixture
def case(tmp_path: Path) -> Case:
    """An agent folder holding the cached consolidated law and the bill."""
    folder = tmp_path / "agent"
    files = folder / "evidence" / "files"
    (files / "web").mkdir(parents=True)
    law = files / "web" / "pisrs-si-pregledPredpisa-id-ZAKO9999-rendered.txt"
    law.write_text(LAW, encoding="utf-8")
    law.with_suffix(".json").write_text(json.dumps(
        {"url": "https://pisrs.si/pregledPredpisa?id=ZAKO9999", "title": "Zakon o pokojninah (ZPok-2) (PISRS)",
         "fetched": "2026-11-20", "kind": "html"}), encoding="utf-8")
    lawdiff_case = Case(folder, law, files / "user-zuk.txt")
    _write_bill(lawdiff_case, BILL)
    return lawdiff_case


def _write_bill(lawdiff_case: Case, text: str) -> None:
    """Cache `text` as the user-supplied bill."""
    lawdiff_case.bill.write_text(text, encoding="utf-8")
    lawdiff_case.bill.with_suffix(".json").write_text(json.dumps(
        {"url": "../sources/zuk.pdf", "title": "", "kind": "pdf", "user_supplied": True}), encoding="utf-8")


def _run_evidence(*args: str) -> subprocess.CompletedProcess[str]:
    """Run evidence.py with `args`."""
    return subprocess.run([sys.executable, str(SCRIPTS / "evidence.py"), *args], capture_output=True, text=True)


def _run_lawdiff(lawdiff_case: Case, *extra: str) -> tuple[str, list[str]]:
    """Run lawdiff on the case and return its stdout and the lines of the file it wrote."""
    completed = _run_evidence("lawdiff", str(lawdiff_case.folder), str(lawdiff_case.bill), str(lawdiff_case.law), *extra)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    lawdiff_file = lawdiff_case.folder / "evidence" / "files" / "lawdiff" / "ZPok-2-ZUK.txt"
    return completed.stdout, lawdiff_file.read_text(encoding="utf-8").splitlines()


def _version_paragraph(lines: list[str], article: str, label: str) -> str:
    """The paragraph after the line starting with `label` in the block of the law's `article`."""
    start = next(i for i, line in enumerate(lines) if line.startswith(f"== {article} ZPok-2"))
    line_index = next(i for i in range(start + 1, len(lines)) if lines[i].startswith(label))
    return lines[line_index + 1]


def test_a_replaced_article_shows_the_consolidated_text_before_and_the_bills_text_after(case: Case) -> None:
    printed, lines = _run_lawdiff(case)
    assert _version_paragraph(lines, "2. člen", "before:") == (
        "2. člen (najnižja pokojnina) (1) Najnižja pokojnina znaša 500 eurov. "
        "(2) Zavarovancu, ki uveljavi predčasne ali starostne pokojnine, se pokojnina usklajuje. "
        "(3) Znesek se usklajuje: - januarja in - julija. (4) Podatke sporoči zavod.")
    assert _version_paragraph(lines, "2. člen", "after:") == (
        "2. člen (najnižja pokojnina) (1) Najnižja pokojnina znaša 600 eurov. "
        "(2) Zavarovancu se pokojnina usklajuje. (3) Znesek se usklajuje januarja.")
    assert "== 2. člen ZPok-2, amended by 2. člen ZUK: parsed" in lines


def test_a_deleted_article_has_no_after_and_a_new_one_no_before(case: Case) -> None:
    _, lines = _run_lawdiff(case)
    assert _version_paragraph(lines, "3.a člen", "before:") == (
        "3.a člen (izplačilo dela pokojnine) Zavarovancu se izplača 40 % pokojnine.")
    assert _version_paragraph(lines, "3.a člen", "after:") == "(deleted)"
    assert _version_paragraph(lines, "3.b člen", "before:") == "(none: a new article)"
    assert _version_paragraph(lines, "3.b člen", "after:") == (
        "3.b člen (dvojni status) (1) Zavarovanec ima hkrati dva statusa. (2) Izplača se mu 100 % pokojnine.")
    assert "== 3.b člen ZPok-2, added by 4. člen ZUK: parsed" in lines


def test_only_the_bills_section_on_this_law_is_used(case: Case) -> None:
    printed, lines = _run_lawdiff(case)
    headers = [line for line in lines if line.startswith("== ")]
    assert len(headers) == 3, headers  # 2., 3.a, 3.b: not the other act's 5. člen, not the transitional 6.
    assert "3 of 3 amending articles parsed" in printed


def test_an_article_it_cannot_apply_is_shown_as_both_full_texts(case: Case) -> None:
    _write_bill(case, BILL.replace("2. ZAKON O DAVKIH", "4.a člen\nV 4. členu se stavek prestavi na konec. 2. ZAKON O DAVKIH"))
    printed, lines = _run_lawdiff(case)
    assert "4. člen: unparsed (by 4.a člen)" in printed
    assert "3 of 4 amending articles parsed" in printed
    line_index = next(i for i, line in enumerate(lines) if line.startswith("== 4. člen ZPok-2, amended by 4.a člen ZUK: unparsed"))
    assert lines[line_index + 1:line_index + 5] == [
        "current article: 4. člen ZPok-2 in force", "4. člen (stopnja) Stopnja znaša 25 % in se šteje kot dokončni davek.",
        "amending article: 4.a člen ZUK", "4.a člen V 4. členu se stavek prestavi na konec."]


def test_words_and_paragraphs_are_struck_out_and_the_rest_renumbered(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 2. členu v drugem odstavku črta besedilo »predčasne ali«.\n"
                           "Tretji odstavek se črta.\nDosedanji četrti odstavek postane tretji odstavek."))
    _, lines = _run_lawdiff(case)
    assert _version_paragraph(lines, "2. člen", "after:") == (
        "2. člen (najnižja pokojnina) (1) Najnižja pokojnina znaša 500 eurov. "
        "(2) Zavarovancu, ki uveljavi starostne pokojnine, se pokojnina usklajuje. "
        "(3) Podatke sporoči zavod.")


def test_a_paragraph_is_replaced_and_a_new_one_added_after_it(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 3. členu prvi odstavek spremeni tako, da se glasi:\n"
                           "»(1) Delno pokojnino dobi, kdor dela.«.\n"
                           "Za prvim odstavkom se doda nov drugi odstavek, ki se glasi:\n»(2) Nov odstavek.«.\n"
                           "Dosedanji drugi odstavek postane tretji odstavek."))
    _, lines = _run_lawdiff(case)
    assert _version_paragraph(lines, "3. člen", "after:") == (
        "3. člen (delna pokojnina) (1) Delno pokojnino dobi, kdor dela. (2) Nov odstavek. "
        "(3) Delna pokojnina znaša polovico.")


def test_words_that_stand_more_than_once_in_the_paragraph_are_left_unparsed(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 3. členu v prvem odstavku črtata besedi »ali starostne«."))
    printed, _ = _run_lawdiff(case)
    assert "3. člen: unparsed (by 2. člen): »ali starostne« stands 2 times in the 1st paragraph" in printed


def test_words_are_replaced_and_an_unnumbered_article_gets_numbered_paragraphs(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 4. členu v besedilu člena, ki se označi kot prvi odstavek, stopnja »25 %« "
                           "nadomesti s stopnjo »15 %«.\nZa prvim odstavkom se doda nov drugi odstavek, ki se glasi:\n"
                           "»(2) Za najem mladim je stopnja 5 %.«.",
                           "V 3. členu se v naslovu člena beseda »delna« nadomesti z besedo »polovična«."))
    printed, lines = _run_lawdiff(case)
    assert _version_paragraph(lines, "4. člen", "after:") == (
        "4. člen (stopnja) (1) Stopnja znaša 15 % in se šteje kot dokončni davek. "
        "(2) Za najem mladim je stopnja 5 %.")
    assert _version_paragraph(lines, "3. člen", "after:").startswith("3. člen (polovična pokojnina) (1)")
    assert "2 of 2 amending articles parsed" in printed


def test_articles_picks_the_amending_articles_when_the_bill_names_the_law_otherwise(case: Case) -> None:
    _write_bill(case, BILL.replace("V Zakonu o pokojninah", "V Zakonu o pokojninskem zavarovanju"))
    completed = _run_evidence("lawdiff", str(case.folder), str(case.bill), str(case.law))
    assert completed.returncode != 0
    assert "--articles" in completed.stdout + completed.stderr
    printed, lines = _run_lawdiff(case, "--articles", "3,4")
    assert [line for line in lines if line.startswith("== ")] == [
        "== 3.a člen ZPok-2, amended by 3. člen ZUK: parsed", "== 3.b člen ZPok-2, added by 4. člen ZUK: parsed"]


def test_quote_cites_a_version_and_the_quote_points_at_the_consolidated_law(case: Case) -> None:
    _, lines = _run_lawdiff(case)
    paragraph_number = next(i for i, line in enumerate(lines) if line.startswith("before:")) + 2  # paragraph number of the text
    completed = _run_evidence("quote", str(case.folder), str(case.folder / "evidence/files/lawdiff/ZPok-2-ZUK.txt"), str(paragraph_number),
                "--id", "E-PRO-001", "--added-by", "PRO", "--stage", "opening", "--title", "ZPok-2, 2. člen",
                "--publisher", "PIS", "--language", "sl", "--from", "(1)", "--to", "500 eurov.")
    assert completed.returncode == 0, completed.stderr
    evidence_text = (case.folder / "evidence" / "E-PRO-001.md").read_text(encoding="utf-8")
    assert "url: https://pisrs.si/pregledPredpisa?id=ZAKO9999" in evidence_text
    assert "> (1) Najnižja pokojnina znaša 500 eurov." in evidence_text
    assert "source_file: evidence/files/lawdiff/ZPok-2-ZUK.txt" in evidence_text
    assert "> before: 2. člen ZPok-2 in force" in evidence_text  # the context names the version quoted
    completed = _run_evidence("verify", str(case.folder), "E-PRO-001")
    assert "| E-PRO-001 | exact |" in completed.stdout


def test_renumbering_that_disagrees_with_the_bill_is_left_unparsed(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 2. členu tretji odstavek črta.\nDosedanji četrti odstavek postane peti odstavek."))
    printed, _ = _run_lawdiff(case)
    assert "2. člen: unparsed (by 2. člen): the bill makes the old 4th paragraph the 5th, lawdiff the 3rd" in printed


def test_renumbering_in_one_article_does_not_touch_another_article_the_same_amendment_edits(case: Case) -> None:
    _write_bill(case, build_bill(f"{LAW_CITATION} v 2. členu tretji odstavek črta.\nDosedanji četrti odstavek postane tretji odstavek.\n"
                           "V 3. členu se v drugem odstavku beseda »polovico« nadomesti z besedo »tretjino«."))
    printed, lines = _run_lawdiff(case)
    assert "1 of 1 amending articles parsed" in printed
    assert _version_paragraph(lines, "3. člen", "after:") == (
        "3. člen (delna pokojnina) (1) Delno pokojnino lahko dobi, kdor dela ali starostne ure ali "
        "starostne dni. (2) Delna pokojnina znaša tretjino.")


def test_an_unparsed_article_is_shown_against_the_article_it_amends_not_one_it_mentions(case: Case) -> None:
    _write_bill(case, BILL.replace("2. ZAKON O DAVKIH",
                                 "4.a člen\nSkladno z 2. členom se v 4. členu stavek prestavi na konec. 2. ZAKON O DAVKIH"))
    printed, lines = _run_lawdiff(case)
    assert "4. člen: unparsed (by 4.a člen)" in printed
    assert any(line.startswith("== 4. člen ZPok-2, amended by 4.a člen ZUK: unparsed") for line in lines), lines
