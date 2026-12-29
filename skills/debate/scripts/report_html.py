#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["markdown==3.7"]
# ///
"""Build report.html from a finished debate folder.

--short builds the Short Report instead (scripts/short_html.py; outputs/report-short.md → report-short.html).

The project folder holds sources/ (the user's files), agent/ (the debate record) and
outputs/ (the Reports); agent/ itself is accepted too. A folder with no agent/ is read as
an older, flat debate folder and the Report is written into it.

Reads outputs/report.md, then agent/figures.json (optional), agent/motion.md, agent/state.md
(optional), the case files and agent/evidence/E-*.md, and writes one self-contained
outputs/report.html: the Report text with every Evidence ID opening its quote, translation and Audit verdict; charts of the record (Evidence quality and Audit
results per Side, crux status per Dimension), each with an info pop-up that explains it;
the Evidence Requests the debate could not get (from state.md, as written there);
the Judge's figures from figures.json; and, when outputs/confrontation.md exists, the
Confrontation tab (each Dimension's turns as chat bubbles; the check is in ledger.py).

The interface language follows "Report language" in motion.md (English and Slovenian
have interface strings; others fall back to English). --lang <code> builds a translated
Report instead: it reads report-<code>.md, figures-<code>.json and motion-<code>.md
(each falling back to the untranslated file) and confrontation-<code>.md (no fallback), and
writes report-<code>.html.

Prints problems one per line, like ledger.py:
  FIGURE   a figure in figures.json is malformed or cites Evidence that is missing,
           failed the Audit or was never audited; or a bar value or line point (y) is in none
           of the Evidence it cites, even rounded and allowing for the unit (the NUMBER check):
           "is computed (see its note)" when the note shows a computation, unless the note
           names a calc whose result the value is
  CAPTION  a figure's caption or note states a number (a rate, or an amount of 100 or
           more) that is neither in the figure's data nor in its Evidence quotes
  STATUS   an Open Question in the Report lacks its "· Status: …" marker
  NUMBER   a sentence states a number that none of the Evidence it cites contains (in its Quote, Translation
           or Context), even rounded: a typo, a number from elsewhere, or arithmetic with no calc Evidence
  LANG     the Report language has no interface strings; English is used
  REQUEST  an Evidence Request in state.md has a status other than open, partial,
           fulfilled or unavailable; it is shown as open
Exit code 0 whatever problems are found; 2 (an argparse error) for a bad command line.
"""
import argparse
import html
import json
import math
import os
import re
import sys
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict

import markdown  # type: ignore[import-untyped]  # markdown ships no type stubs

sys.path.insert(0, str(Path(__file__).parent))
import numcheck  # noqa: E402
from ledger import (  # noqa: E402
    CLAIM_ID_PATTERN,
    CLAIM_RE,
    EVIDENCE_ID_PATTERN,
    FILE_RE,
    audit_field,
    frontmatter,
    parse_confrontation,
)

SIDES = ("PRO", "CON")
TIERS = ("A", "B", "C", "D")
AUDIT = ("passed", "partial", "failed", "not audited")
STATUS = ("settled", "leaning Pro", "leaning Con", "unsettled")
problems: list[str] = []


class Evidence(TypedDict):
    """One E-*.md file, as load_evidence reads it."""
    id: str
    side: str
    title: str
    publisher: str
    published: str
    url: str
    archive_url: str
    quote: str
    translation: str
    tier: str
    audit: str
    result: str
    found: str
    supports: str
    cherry: str
    funder: str
    notes: str
    kind: str
    numbers: list[Any]  # whatever numcheck.evidence_numbers returns
    calc_result: list[Any]  # whatever numcheck.numbers returns


class Claim(TypedDict):
    """One claim in the debate: its side, type and whether it is still pending."""
    side: str
    type: str
    pending: bool


class Crux(TypedDict):
    """One dimension's crux summary: its dimension, the number of settled points, the factual disputes and the number of value disagreements."""
    dim: str
    settled: int
    factual: list[str]
    value: int


# One Evidence Request row of state.md: text fields keyed by REQ_COLS (plus "missing"), and "ids" as a list of Evidence IDs.
Request = dict[str, Any]

# A figure as the Judge wrote it in figures.json: parsed JSON, validated by check_figure, so the shape is not known up front.
Figure = dict[str, Any]
EVIDENCE_FOLDER = "evidence"  # the Evidence folder as seen from the page; set in main()


# ---------- interface language ----------
# Canonical keys stay English (statuses, audit results, Claim types); translate_ui() gives the label.
# Report markers are parsed in either language: "· Status: leaning Pro" or "· Stanje: v prid strani Za".

# The interface strings mix text, tuples, lists and nested dicts, and are looked up by key at run time.
STRINGS: dict[str, dict[str, Any]] = {
    "en": {
        "lang": "en", "title_prefix": "Debate Report: ", "kicker": "Debate Report",
        "motion_label": "Motion debated (the proposition the two Sides argued, not a recommendation):",
        "notice": "This report maps the evidence and the cruxes. It does not recommend a decision: once the facts are laid out, the choice depends on your values.",
        "nav_record": "The record at a glance", "nav_figures": "Key figures", "nav_report": "Full report", "nav_method": "Methodology",
        "nav_confrontation": "Confrontation", "not_shown": "Not shown",
        "confrontation_note": "An edited rendering of the written cases, not a real conversation. Each turn paraphrases the Claims and responses whose IDs follow it, and adds nothing to them. Pro speaks first at every Stage only by convention; the last word is not the winning one, and the Confrontation carries no verdict.",
        "method_word": "Methodology",
        "record_lede": "How well each Side's Evidence held up. Bar length is the share of that Side's Evidence; the number at the end is the count. These charts describe the sources, not who is right.",
        "tier_title": "Evidence by Source Tier", "tier_sub": "A primary · B independent expert · C interested party · D opinion",
        "audit_title": "Audit result", "audit_sub": "Quote found verbatim, in context, and supports the Claim",
        "items": "pieces of Evidence", "of": "of", "table_view": "Table view",
        "claims_word": "Claims", "concessions": "Concessions", "pending": "still pending Evidence",
        "crux_title": "Where each Dimension stands", "dim_jump": "Dimensions",
        "crux_sub": "Settled facts, open questions by status, and what depends on your values: the questions only your priorities can answer",
        "crux_cols": ("Dimension", "Settled", "Open questions", "Depends on your values"), "none": "none",
        "no_figure": "no figure", "evidence_col": " (Evidence)",
        "figures_lede": "What the act changes, in numbers. Every value comes from audited Evidence; hover a mark for its source, click it to read the quote.",
        "evidence_label": "Evidence",
        "PRO": "Pro", "CON": "Con",
        "passed": "passed", "partial": "partial", "failed": "failed", "not audited": "not audited",
        "settled": "settled", "leaning Pro": "leaning Pro", "leaning Con": "leaning Con", "unsettled": "unsettled", "value question": "value question",
        "Factual": "factual", "Inference": "inference", "Predictive": "predictive", "Value": "value",
        "Side": "Side", "Category": "Category", "Series": "Series", "Evidence": "Evidence",
        "label_Settled": "Settled", "label_Open questions": "Open questions", "label_Value questions": "Depends on your values",
        "about": "About", "close": "Close",
        "dlg": {"quote": "Quote", "translation": "Translation", "close": "Close", "source": "source", "archived": "archived copy", "file": "Evidence file",
                "audit": "Audit", "tier": "Source Tier", "found": "Quote found", "supports": "Supports", "cherry": "Cherry-picked",
                "funder": "Funder", "notes": "Auditor notes"},
        "info_tier_title": "Source Tiers",
        "info_tier_intro": "Each piece of Evidence is graded by the source the quote comes from, not by what it says. Every quote from the same document gets the same tier.",
        "tier_names": {"A": "A · primary", "B": "B · independent expert", "C": "C · interested party", "D": "D · opinion"},
        "tier_defs": {"A": "Primary or authoritative sources.", "B": "Independent expert bodies and factual reporting by quality media.",
                      "C": "Sources with a stake in the outcome. For these, the record states who runs or funds them.",
                      "D": "Opinion: columns, commentary, blogs, social media."},
        "tier_examples": "In this debate:",
        "tier_none": "Evidence the Auditor has not (yet) checked.",
        "info_tier_outro": "A higher tier means a more reliable source, not that a Side is right. Click an E-… label to see the tier of that piece of Evidence.",
        "info_audit_intro": "An independent Auditor reopened every piece of Evidence in its source document and checked three things: whether the quote really is in the source, whether the surrounding text weakens or reverses it (cherry-picking), and whether it supports the Claims that cite it.",
        "audit_defs": {"passed": "The quote is in the source verbatim, is not taken out of context, and fully supports every Claim that cites it.",
                       "partial": "The quote is in the source only in different wording with the same meaning, or its context limits it, or it only partly supports at least one Claim (e.g. a narrow finding stretched into a broad conclusion).",
                       "failed": "The quote is not in the source, means something different, or the source cannot be reached; or it supports none of the Claims that cite it.",
                       "not audited": "The Evidence has not been audited yet."},
        "info_audit_outro": "The audit details (quote found, context, support for each Claim, notes) are in each piece of Evidence's window.",
        "info_claims_title": "Claim types",
        "info_claims_intro": "Every Advocate's Claim carries a type label that says how much weight it bears.",
        "claim_defs": [("Factual", "A Claim about what is; it must cite Evidence."),
                       ("Inference", "A conclusion drawn from Evidence; it cites the Evidence it builds on and shows the reasoning step."),
                       ("Predictive", "“This will cause …”; it cites Evidence for the mechanism or for comparable cases elsewhere."),
                       ("Value", "A view on what is right or matters more (e.g. fairness); it has no Evidence, because no source can answer it, only your priorities."),
                       ("Concessions", "How many times this Side, in its responses, conceded a Claim of the other Side because it had no counter. Conceded Claims count as settled."),
                       ("Pending Evidence", "The Claim rests on a document the Advocate could not obtain (an open Evidence Request); the Report treats it as unsupported.")],
        "req_title": "Evidence the debate could not get",
        "req_sub": "Evidence Requests that are still open, could not be met, or were met only in part: what each was for, what was tried, and what would get it",
        "req_none": "Every Evidence Request was met.",
        "req_status": {"open": "open", "unavailable": "unavailable", "partial": "partly fulfilled"},
        "req_priority": {"critical": "critical", "nice-to-have": "nice-to-have"},
        "req_fields": {"for": "For Claims", "needed": "Needed", "tried": "Tried", "where": "Where to get it",
                       "effort": "Effort", "missing": "Still missing"},
    },
    "sl": {
        "lang": "sl", "title_prefix": "Poročilo o razpravi: ", "kicker": "Poročilo o razpravi",
        "motion_label": "Teza razprave (trditev, o kateri sta strani razpravljali, ne priporočilo):",
        "notice": "To poročilo prikazuje dokaze in ključna vprašanja. Ne priporoča odločitve: ko so dejstva predstavljena, je izbira odvisna od vaših vrednot.",
        "nav_record": "Pregled gradiva", "nav_figures": "Ključni podatki", "nav_report": "Celotno poročilo", "nav_method": "Metodologija",
        "nav_confrontation": "Soočenje", "not_shown": "Ni prikazano",
        "confrontation_note": "Urejen prikaz pisnih stališč, ne resničen pogovor. Vsak nastop povzema trditve in odgovore, katerih oznake mu sledijo, in jim ničesar ne dodaja. Stran Za na vsaki stopnji govori prva le po dogovoru; zadnja beseda ni zmagovalna, soočenje pa ne daje razsodbe.",
        "method_word": "Metodologija",
        "record_lede": "Kako so se obnesli dokazi posamezne strani. Dolžina stolpca je delež dokazov te strani, število na koncu pa njihovo število. Grafi opisujejo vire, ne tega, kdo ima prav.",
        "tier_title": "Dokazi po ravni vira", "tier_sub": "A primarni vir · B neodvisna strokovna institucija · C zainteresirana stran · D mnenje",
        "audit_title": "Rezultat preverjanja", "audit_sub": "Navedek je bil najden dobesedno, v kontekstu, in podpira trditev",
        "items": "dokazov", "of": "od", "table_view": "Prikaz v tabeli",
        "claims_word": "trditev", "concessions": "priznanj", "pending": "trditev še čaka na dokaze",
        "crux_title": "Stanje po področjih", "dim_jump": "Področja",
        "crux_sub": "Razrešena dejstva, odprta vprašanja po stanju in kar je odvisno od vaših vrednot: vprašanja, na katera lahko odgovorijo le vaše prioritete",
        "crux_cols": ("Področje", "Razrešeno", "Odprta vprašanja", "Odvisno od vaših vrednot"), "none": "jih ni",
        "no_figure": "ni podatka", "evidence_col": " (dokazi)",
        "figures_lede": "Kaj zakon spreminja, v številkah. Vsaka vrednost izhaja iz preverjenih dokazov; za vir se z miško postavite na oznako, s klikom preberete navedek.",
        "evidence_label": "Dokazi",
        "PRO": "Za", "CON": "Proti",
        "passed": "ustreza", "partial": "delno ustreza", "failed": "ne ustreza", "not audited": "ni preverjeno",
        "settled": "razrešeno", "leaning Pro": "v prid strani Za", "leaning Con": "v prid strani Proti", "unsettled": "nerazrešeno", "value question": "vrednostno vprašanje",
        "Factual": "dejstvenih", "Inference": "sklepov", "Predictive": "napovedi", "Value": "vrednostnih",
        "Side": "Stran", "Category": "Kategorija", "Series": "Niz", "Evidence": "Dokazi",
        "label_Settled": "Ugotovljeno", "label_Open questions": "Odprta vprašanja", "label_Value questions": "Odvisno od vaših vrednot",
        "about": "Pojasnilo", "close": "Zapri",
        "dlg": {"quote": "Navedek", "translation": "Prevod", "close": "Zapri", "source": "vir", "archived": "arhivirana kopija", "file": "Datoteka dokaza",
                "audit": "Preverjanje", "tier": "Raven vira", "found": "Navedek najden", "supports": "Podpira", "cherry": "Selektivno izbran",
                "funder": "Financer / povezanost", "notes": "Opombe preverjevalca"},
        "info_tier_title": "Ravni virov",
        "info_tier_intro": "Vsak dokaz dobi raven glede na vir, iz katerega je navedek, ne glede na to, kaj trdi. Vsi navedki iz istega dokumenta imajo isto raven.",
        "tier_names": {"A": "A · primarni vir", "B": "B · neodvisna strokovna institucija", "C": "C · zainteresirana stran", "D": "D · mnenje"},
        "tier_defs": {"A": "Primarni ali avtoritativni viri.", "B": "Neodvisne strokovne institucije in dejstveno poročanje kakovostnih medijev.",
                      "C": "Viri, ki jim izid ni vseeno. Pri teh virih je zapisano, kdo jih vodi ali financira.",
                      "D": "Mnenje: kolumne, komentarji, blogi, družbena omrežja."},
        "tier_examples": "V tej razpravi:",
        "tier_none": "Dokaz, ki ga revizor (še) ni pregledal.",
        "info_tier_outro": "Višja raven pomeni bolj zanesljiv vir, ne pa, da ima stran prav. Raven posameznega dokaza je vidna v njegovem oknu ob kliku na oznako E-….",
        "info_audit_intro": "Neodvisni revizor je vsak dokaz ponovno odprl v izvornem dokumentu in preveril tri stvari: ali navedek v viru res obstaja, ali ga okoliško besedilo ne oslabi ali obrne (iztrgan iz konteksta) in ali podpira trditve, ki se nanj sklicujejo.",
        "audit_defs": {"passed": "Navedek je v viru dobesedno, ni iztrgan iz konteksta in v celoti podpira vse trditve, ki ga navajajo.",
                       "partial": "Navedek je v viru le v drugačni ubeseditvi z enakim pomenom, ali pa ga kontekst omeji, ali pa vsaj eno trditev podpira le delno (npr. ozka ugotovitev, raztegnjena v širok sklep).",
                       "failed": "Navedka v viru ni, ima drugačen pomen ali vir ni dosegljiv, ali pa ne podpira nobene trditve, ki ga navaja.",
                       "not audited": "Revizija dokaza še ni bila opravljena."},
        "info_audit_outro": "Podrobnosti revizije (najden navedek, kontekst, podpora trditvam, opombe) so v oknu posameznega dokaza.",
        "info_claims_title": "Vrste trditev",
        "info_claims_intro": "Vsaka trditev zagovornika je označena z vrsto, ki pove, koliko teže nosi.",
        "claim_defs": [("dejstvena", "Trditev o tem, kar je; mora navesti dokaz."),
                       ("sklep", "Izpeljava iz dokazov; navede dokaze, na katere se opira, in pokaže korak sklepanja."),
                       ("napoved", "»To bo povzročilo …«; navede dokaze za mehanizem ali za primerljive primere drugod."),
                       ("vrednostna", "Stališče o tem, kaj je prav ali pomembneje (npr. pravičnost); nima dokazov, saj nanje ne more odgovoriti noben vir, temveč le vaše prioritete."),
                       ("priznanja", "Kolikokrat je ta stran v odgovorih priznala trditev nasprotne strani, ker nanjo ni imela protiargumenta. Priznane trditve se štejejo kot razrešene."),
                       ("čaka na dokaze", "Trditev se opira na dokument, ki ga zagovornik ni mogel pridobiti (odprta zahteva za dokaz); v poročilu velja za nepodprto.")],
        "req_title": "Dokazi, ki jih razprava ni dobila",
        "req_sub": "Zahteve za dokaze, ki so še odprte, jih ni bilo mogoče izpolniti ali so bile izpolnjene le delno: za kaj so bile, kaj je bilo poskušeno in kako bi dokaz lahko dobili",
        "req_none": "Vse zahteve za dokaze so bile izpolnjene.",
        "req_status": {"open": "odprta", "unavailable": "ni na voljo", "partial": "delno izpolnjena"},
        "req_priority": {"critical": "ključna", "nice-to-have": "dobrodošla"},
        "req_fields": {"for": "Za trditve", "needed": "Potrebno", "tried": "Poskušeno", "where": "Kje ga dobiti",
                       "effort": "Zahtevnost", "missing": "Še manjka"},
    },
}
LANG_NAMES = {"english": "en", "en": "en", "slovenian": "sl", "slovene": "sl", "slovenščina": "sl", "slovensko": "sl", "sl": "sl"}
UI = STRINGS["en"]


def translate_ui(key: str) -> Any:  # Any: the value is whatever kind of string table entry key names
    """Returns the report-language entry for the string-table key, or the key itself when the table has no such entry."""
    return UI.get(key, key)


# Report markers accepted in any supported language, mapped to the canonical key
STATUS_WORDS = {word: status for lang in STRINGS.values() for status in STATUS for word in (status, lang[status])}
STATUS_RE = "|".join(sorted(map(re.escape, STATUS_WORDS), key=len, reverse=True))
STATUS_MARK = rf"· (?:Status|Stanje): ({STATUS_RE})\b(?: \([^)]*\))?"
BLOCKS = ("Settled", "Open questions", "Value questions")
# Labels older Reports used before Open Questions and Value Questions were renamed; still read.
LEGACY_LABELS = {"Factual Cruxes": "Open questions", "Dejstvena ključna vprašanja": "Open questions",
                 "Value Cruxes": "Value questions", "Vrednostna ključna vprašanja": "Value questions"}
LABEL_WORDS = {lang[f"label_{block}"]: block for lang in STRINGS.values() for block in BLOCKS} | LEGACY_LABELS
LABEL_RE = "|".join(sorted(map(re.escape, LABEL_WORDS), key=len, reverse=True))


# ---------- reading the record ----------

def section(text: str, name: str) -> str:
    """Returns the quoted (`>`) lines of the `## name` section as one text, or an empty string when the section is missing."""
    match = re.search(rf"^## {re.escape(name)}\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not match:
        return ""
    return "\n".join(line[1:].strip() for line in match.group(1).splitlines() if line.startswith(">") and line[1:].strip()).strip()


def audit_result(text: str) -> str:
    """Returns the audit verdict of an Evidence file: `passed`, `partial`, `failed`, or `not audited` when it has no audit."""
    found = audit_field(text, "Quote found").lower()
    if not found:
        return "not audited"
    match = re.match(r"(passed|partial|failed)\b", audit_field(text, "Result"), re.I)
    if match:  # the Auditor's own verdict (debates audited before the Result line existed fall through)
        return match.group(1).lower()
    return infer_result(found, audit_field(text, "Supports"), audit_field(text, "Cherry-picked").lower())


def infer_result(found: str, supports_field: str, cherry_picked: str) -> str:
    """Read the verdict out of the free-text fields, by the rule in prompts/auditor.md step 5."""
    # the verdict is the first word after each Claim ID ("CON-C-9 yes: …", "Re PRO-D-11 (Pro) partly");
    # words later in the reason ("(Austria: no maximum)") are not verdicts
    supports = [verdict.lower() for verdict in re.findall(rf"\b{CLAIM_ID_PATTERN}(?:\s*\([^)]{{1,20}}\))?\s*:?\s*(yes|partly|no)\b", supports_field, re.I)]
    # a second verdict inside one entry: "PRO-B-3 yes for Germany's figure; partly for 'a standard instrument'"
    supports += [verdict.lower() for verdict in re.findall(r"(?:^|;\s*)(partly|no) for\b", supports_field, re.I)]
    if not supports and re.match(r"(yes|partly|no)\b", supports_field, re.I):
        supports = [supports_field.split()[0].lower()]
    if found.startswith("no") or (supports and all(verdict == "no" for verdict in supports)):
        return "failed"
    if found.startswith("partial") or cherry_picked.startswith(("yes", "partly", "partially")) or any(verdict != "yes" for verdict in supports):
        return "partial"
    return "passed"


def load_evidence(folder: Path) -> dict[str, Evidence]:
    """Returns the debate's Evidence files, read from its evidence folder, keyed by Evidence ID."""
    evidence_by_id: dict[str, Evidence] = {}
    for path in sorted((folder / "evidence").glob("E-*.md")):
        text = path.read_text(encoding="utf-8")
        metadata = frontmatter(text)
        added_by = metadata.get("added_by", "").upper()
        tier = audit_field(text, "Source Tier").upper()[:1]
        evidence_by_id[path.stem] = {
            "id": path.stem,
            "side": next((side for side in SIDES if added_by.startswith(side)), "OTHER"),
            "title": metadata.get("title", ""),
            "publisher": metadata.get("publisher", ""),
            "published": metadata.get("published", ""),
            "url": metadata.get("url", ""),
            "archive_url": metadata.get("archive_url", ""),
            "quote": section(text, "Quote"),
            "translation": section(text, "Translation"),
            "tier": tier if tier in TIERS else "",
            "audit": audit_result(text),
            "result": audit_field(text, "Result"),
            "found": audit_field(text, "Quote found"),
            "supports": audit_field(text, "Supports"),
            "cherry": audit_field(text, "Cherry-picked"),
            "funder": audit_field(text, "Funder/affiliation"),
            "notes": audit_field(text, "Notes"),
            "kind": metadata.get("kind", ""),
            # for the NUMBER check of figure values
            "numbers": numcheck.evidence_numbers(text),
            "calc_result": numcheck.find_numbers(metadata.get("result", ""), quantities_only=False),
        }
    return evidence_by_id


def load_cases(folder: Path) -> tuple[dict[str, Claim], dict[str, int]]:
    """Returns the debate's claims keyed by ID, and the number of concessions per side."""
    claims: dict[str, Claim] = {}
    concessions = {side: 0 for side in SIDES}
    for path in sorted(folder.glob("*.md")):
        filename_match = FILE_RE.match(path.stem)
        if not filename_match:
            continue
        side = filename_match["side"].upper()
        for line in path.read_text(encoding="utf-8").splitlines():
            claim_match = CLAIM_RE.match(line)
            if claim_match:
                claims[claim_match["id"]] = {"side": side, "type": claim_match["type"], "pending": bool(claim_match["pend"])}
            elif line.startswith("**Re ") and "· Concede" in line:
                concessions[side] += 1
    return claims, concessions


REQUEST_COLUMNS = {"ID": "ids", "Priority": "priority", "For": "for", "Status": "status", "Needed": "needed",
            "Tried": "tried", "Where": "where", "Effort": "effort", "Fulfilled by": "fulfilled"}
REQUEST_STATUSES = ("open", "unavailable", "partial")  # the unmet ones, in the order they are listed


def unmet_requests(state_text: str) -> list[Request] | None:
    """The Evidence Requests in state.md that are not met (open, unavailable, partial).

    None when state.md has no Evidence Requests table, which is not the same as every request met.
    """
    section_match = re.search(r"^## Evidence Requests\s*\n(.*?)(?=^## |\Z)", state_text, re.S | re.M)
    rows = [line.strip().strip("|").split("|") for line in (section_match.group(1) if section_match else "").splitlines() if line.strip().startswith("|")]
    if not rows:
        return None
    column_keys = [REQUEST_COLUMNS.get(cell.strip()) for cell in rows[0]]
    requests: list[Request] = []
    for cells in rows[1:]:
        if all(set(cell.strip()) <= set("-: ") for cell in cells):
            continue
        fields: dict[str, Any] = {key: "" for key in REQUEST_COLUMNS.values()}
        fields.update({key: cell.strip() for key, cell in zip(column_keys, cells, strict=False) if key})
        request: Request = fields
        request["ids"] = [evidence_id.strip() for evidence_id in re.sub(r"\s*\(merged\)\s*$", "", request["ids"], flags=re.I).split("+")]
        # the status is read by its leading word, in any case: "Fulfilled", "unavailable (user declined)";
        # the older "fulfilled (partial)" means partial
        word_match = re.match(r"[a-z-]*", request["status"].lower())
        word = word_match.group(0) if word_match else ""
        request["status"] = "partial" if re.match(r"fulfilled\s*\(partial", request["status"], re.I) else (word or request["status"])
        missing = re.search(r"\bStill missing:\s*(.*)", request["fulfilled"], re.I | re.S)
        request["missing"] = missing.group(1).strip() if missing else ""
        if request["status"] == "fulfilled":
            continue
        if request["status"] not in REQUEST_STATUSES:
            problems.append(f"REQUEST {' + '.join(request['ids'])}: status '{request['status']}' is not one of "
                            f"open, partial, fulfilled, unavailable; shown as open")
            request["status"] = "open"
        requests.append(request)
    # sorted() is stable, so the table's own order breaks ties
    return sorted(requests, key=lambda request: (REQUEST_STATUSES.index(request["status"]), not request["priority"].lower().startswith("critical")))


def read_motion(folder: Path, *, lang: str | None = None) -> tuple[str, dict[str, str], str]:
    """The Motion line and the domain's Source Tier examples ("- A: …" lines)."""
    path = folder / f"motion-{lang}.md" if lang else None
    if not path or not path.exists():
        path = folder / "motion.md"
    if not path.exists():
        return "", {}, ""
    text = path.read_text(encoding="utf-8")
    motion_match = re.search(r"^\*\*(.+?)\*\*\s*$", text, re.M)
    tiers = dict(re.findall(r"^- ([ABCD]): (.+)$", text, re.M))
    language_match = re.search(r"Report language:\s*([^.\n(]+)", text)
    return (motion_match.group(1) if motion_match else ""), tiers, (language_match.group(1).strip() if language_match else "")


def crux_map(report: str) -> list[Crux]:
    """Per Dimension: settled count, Open Question statuses, Value Question count."""
    section_match = re.search(r"^## 2\..*?\n(.*?)(?=^## 3\.|\Z)", report, re.S | re.M)
    cruxes: list[Crux] = []
    for dimension_match in re.finditer(r"^### (.+?)\n(.*?)(?=^### |\Z)", section_match.group(1) if section_match else "", re.S | re.M):
        dimension, body = dimension_match.group(1).strip(), dimension_match.group(2)
        parts = {LABEL_WORDS[label]: content for label, content in re.findall(rf"^\*\*({LABEL_RE})\*\*(?: \([^)]*\))?:?(.*?)(?=^\*\*(?:{LABEL_RE})\*\*|\Z)", body, re.S | re.M)}
        bullets: Callable[[str | None], list[str]] = lambda text: re.findall(r"^\s*[-*] (.+)$", text or "", re.M)  # noqa: E731
        statuses: list[str] = []
        for bullet in bullets(parts.get("Open questions")):
            status_match = re.search(STATUS_MARK, bullet)
            if status_match:
                statuses.append(STATUS_WORDS[status_match.group(1)])
            else:
                problems.append(f"STATUS {dimension}: Open Question without '· Status: …' — {bullet[:80]}")
        cruxes.append({"dim": dimension, "settled": len(bullets(parts.get("Settled"))),
                    "factual": statuses, "value": len(bullets(parts.get("Value questions")))})
    return cruxes


# ---------- SVG helpers ----------

def escape_html(value: object) -> str:
    """Returns the value as text that is safe inside HTML, quotes included."""
    return html.escape(str(value), quote=True)


def nice_ticks(low: float, high: float, *, tick_count: int = 5) -> list[float]:
    """Returns about `n` evenly spaced round axis tick values covering `lo` to `hi`."""
    if high <= low:
        high = low + 1
    raw_step = (high - low) / tick_count
    magnitude = 10 ** math.floor(math.log10(raw_step))
    step = next(multiplier * magnitude for multiplier in (1, 2, 2.5, 5, 10) if multiplier * magnitude >= raw_step)
    start = math.floor(low / step) * step
    ticks: list[float] = []
    tick = start
    while tick <= high + step * 1e-9:
        ticks.append(round(tick, 10))
        tick += step
    if ticks[-1] < high:
        ticks.append(ticks[-1] + step)
    return ticks


def localize_number(text: str) -> str:
    """Returns the formatted number with the report language's separators (Slovenian swaps comma and dot)."""
    return text.replace(",", "\u2009").replace(".", ",").replace("\u2009", ".") if UI["lang"] == "sl" else text


def format_number(value: float | None) -> str:
    """Returns the number as shortened text in the report language, or a dash for `None`."""
    return localize_number(_shorten_number(value))


def format_full_number(value: float | None) -> str:
    """Returns the number in full as text in the report language, or a dash for `None`."""
    return localize_number(_full_number(value))


def _shorten_number(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value) >= 10000:
        return f"{value / 1000:,.0f}K" if abs(value) < 1e6 else f"{value / 1e6:,.1f}M"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _full_number(value: float | None) -> str:
    return "—" if value is None else (f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}".rstrip("0").rstrip("."))


def legend(items: Iterable[tuple[str, str]]) -> str:
    """Returns the HTML legend for the (name, colour) pairs."""
    return '<div class="legend">' + "".join(
        f'<span><i style="background:{color}"></i>{escape_html(translate_ui(name))}</span>' for name, color in items) + "</div>"


def stacked_rows(rows: Sequence[tuple[str, Mapping[str, int]]], keys: Iterable[str], colors: Mapping[str, str], total_label: str) -> str:
    """Horizontal 100% stacked bars. rows: [(label, {key: count})]."""
    width, label_width, bar_height, gap = 380, 44, 22, 14
    height = len(rows) * (bar_height + gap)
    svg_parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    for row_index, (label, counts) in enumerate(rows):
        bar_top = row_index * (bar_height + gap) + 4
        total = sum(counts.values()) or 1
        svg_parts.append(f'<text x="0" y="{bar_top + bar_height / 2 + 4}" class="lab">{escape_html(label)}</text>')
        bar_left = float(label_width)
        available_width = width - label_width - 40
        segments = [(key, counts.get(key, 0)) for key in keys if counts.get(key, 0)]
        for segment_index, (key, count) in enumerate(segments):
            segment_width = available_width * count / total
            gap_width = 2 if segment_index < len(segments) - 1 else 0
            tooltip = f"{label} · {translate_ui(key)}: {count} {translate_ui('of')} {total} {total_label} ({100 * count / total:.0f}{' %' if UI['lang'] == 'sl' else '%'})"
            svg_parts.append(f'<rect x="{bar_left:.1f}" y="{bar_top}" width="{max(segment_width - gap_width, 1):.1f}" height="{bar_height}" rx="{3 if segment_index in (0, len(segments) - 1) else 0}" '
                       f'fill="{colors[key]}" data-tip="{escape_html(tooltip)}" tabindex="0"/>')
            bar_left += segment_width
        svg_parts.append(f'<text x="{width - 34}" y="{bar_top + bar_height / 2 + 4}" class="lab num">{sum(counts.values())}</text>')
    svg_parts.append("</svg>")
    return "".join(svg_parts)


def table(headers: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
    """Returns an HTML details block holding the headers and rows as a table."""
    header_cells = "".join(f"<th>{escape_html(translate_ui(header))}</th>" for header in headers)
    body_rows = "".join("<tr>" + "".join(f"<td>{escape_html(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<details class="tv"><summary>{translate_ui('table_view')}</summary><table><thead><tr>{header_cells}</tr></thead><tbody>{body_rows}</tbody></table></details>'


# ---------- record charts ----------

def info(key: str, title: str, inner: str) -> str:
    """An "i" button that opens a pop-up explaining a chart; keeps definitions out of the page flow."""
    return (f'<button type="button" class="ib" popovertarget="info-{key}" aria-label="{escape_html(translate_ui("about"))}: {escape_html(title)}">i</button>'
            f'<div popover id="info-{key}" class="infopop"><div class="ih"><b>{escape_html(title)}</b>'
            f'<button type="button" class="ix" popovertarget="info-{key}" popovertargetaction="hide" aria-label="{escape_html(translate_ui("close"))}">×</button></div>{inner}</div>')


def info_tier(domain_tiers: Mapping[str, str]) -> str:
    """Returns the HTML info panel that explains the source tiers, with the examples for each domain's tier."""
    definitions = "".join(f'<dt>{escape_html(translate_ui("tier_names")[tier])}</dt><dd>{escape_html(translate_ui("tier_defs")[tier])}'
                 + (f' {escape_html(translate_ui("tier_examples"))} {escape_html(domain_tiers[tier])}' if tier in domain_tiers else "") + "</dd>" for tier in TIERS)
    definitions += f'<dt>{escape_html(translate_ui("not audited"))}</dt><dd>{escape_html(translate_ui("tier_none"))}</dd>'
    return info("tier", translate_ui("info_tier_title"), f'<p>{escape_html(translate_ui("info_tier_intro"))}</p><dl>{definitions}</dl><p>{escape_html(translate_ui("info_tier_outro"))}</p>')


def info_audit() -> str:
    """Returns the HTML info panel that explains the audit values."""
    definitions = "".join(f'<dt>{escape_html(translate_ui(audit))}</dt><dd>{escape_html(translate_ui("audit_defs")[audit])}</dd>' for audit in AUDIT)
    return info("audit", translate_ui("audit_title"), f'<p>{escape_html(translate_ui("info_audit_intro"))}</p><dl>{definitions}</dl><p>{escape_html(translate_ui("info_audit_outro"))}</p>')


def info_claims() -> str:
    """Returns the HTML info panel that explains the claim types."""
    definitions = "".join(f"<dt>{escape_html(term)}</dt><dd>{escape_html(definition)}</dd>" for term, definition in translate_ui("claim_defs"))
    return info("claims", translate_ui("info_claims_title"), f'<p>{escape_html(translate_ui("info_claims_intro"))}</p><dl>{definitions}</dl>')


def record_charts(evidence_by_id: Mapping[str, Evidence], claims: Mapping[str, Claim], concessions: Mapping[str, int], cruxes: Sequence[Crux],
                  domain_tiers: Mapping[str, str], *, evidence_requests: Sequence[Request] | None = None) -> str:
    """The glance tab's charts; evidence_requests is the list of unmet Evidence Requests, or None when there is no state file."""
    tier_colors = {"A": "var(--seq-a)", "B": "var(--seq-b)", "C": "var(--seq-c)", "D": "var(--seq-d)", "not audited": "var(--none)"}
    audit_colors = {"passed": "var(--good)", "partial": "var(--warning)", "failed": "var(--critical)", "not audited": "var(--none)"}
    side_names = {side: translate_ui(side) for side in SIDES}
    tiers: dict[str, dict[str, int]] = {side: {} for side in SIDES}
    audits: dict[str, dict[str, int]] = {side: {} for side in SIDES}
    for evidence in evidence_by_id.values():
        if evidence["side"] not in SIDES:
            continue
        tier = evidence["tier"] or "not audited"
        tiers[evidence["side"]][tier] = tiers[evidence["side"]].get(tier, 0) + 1
        audits[evidence["side"]][evidence["audit"]] = audits[evidence["side"]].get(evidence["audit"], 0) + 1
    tier_keys = list(TIERS) + ["not audited"]
    html_parts = [f'<section class="glance" id="record"><h2>{escape_html(translate_ui("nav_record"))}</h2>',
           f'<p class="lede">{escape_html(translate_ui("record_lede"))}</p>',
           f'<div class="grid2"><figure><figcaption><b>{escape_html(translate_ui("tier_title"))}{info_tier(domain_tiers)}</b><span>{escape_html(translate_ui("tier_sub"))}</span></figcaption>',
           stacked_rows([(side_names[side], tiers[side]) for side in SIDES], tier_keys, tier_colors, translate_ui("items")),
           legend([(tier_key, tier_colors[tier_key]) for tier_key in tier_keys]),
           table(["Side"] + tier_keys, [[side_names[side]] + [tiers[side].get(tier_key, 0) for tier_key in tier_keys] for side in SIDES]),
           f'</figure><figure><figcaption><b>{escape_html(translate_ui("audit_title"))}{info_audit()}</b><span>{escape_html(translate_ui("audit_sub"))}</span></figcaption>',
           stacked_rows([(side_names[side], audits[side]) for side in SIDES], AUDIT, audit_colors, translate_ui("items")),
           legend([(audit, audit_colors[audit]) for audit in AUDIT]),
           table(["Side"] + list(AUDIT), [[side_names[side]] + [audits[side].get(audit, 0) for audit in AUDIT] for side in SIDES]),
           "</figure></div>"]
    # claims / concessions / pending tiles
    claim_types = ("Factual", "Inference", "Predictive", "Value")
    side_summaries = []
    for side in SIDES:
        side_claims = [claim for claim in claims.values() if claim["side"] == side]
        side_summaries.append((side_names[side], len(side_claims), {claim_type: sum(claim["type"] == claim_type for claim in side_claims) for claim_type in claim_types},
                     concessions[side], sum(claim["pending"] for claim in side_claims)))
    html_parts.append('<div class="tiles">')
    for i, (name, claim_count, by_type, concession_count, pending_count) in enumerate(side_summaries):
        type_summary = " · ".join(f"{count} {translate_ui(claim_type)}" for claim_type, count in by_type.items())
        html_parts.append(f'<div class="tile"><span class="tl">{name}{info_claims() if i == 0 else ""}</span><span class="tv2">{claim_count}<small> {translate_ui("claims_word")}</small></span>'
                   f'<span class="ts">{type_summary}</span><span class="ts">{concession_count} {translate_ui("concessions")} · {pending_count} {translate_ui("pending")}</span></div>')
    html_parts.append("</div>")
    # crux map
    if cruxes:
        status_colors = {"settled": "var(--st-settled)", "leaning Pro": "var(--pro)", "leaning Con": "var(--con)", "unsettled": "var(--st-open)"}
        html_parts.append(f'<figure class="wide"><figcaption><b>{escape_html(translate_ui("crux_title"))}</b><span>{escape_html(translate_ui("crux_sub"))}</span></figcaption>'
                   '<table class="cruxmap"><thead><tr>' + "".join(f"<th>{escape_html(column)}</th>" for column in translate_ui("crux_cols")) + '</tr></thead><tbody>')
        for crux in cruxes:
            chips = "".join(f'<i class="chip" style="--c:{status_colors[status]}" data-tip="{escape_html(translate_ui(status))}" tabindex="0"></i>' for status in crux["factual"]) or f'<span class="muted">{translate_ui("none")}</span>'
            anchor = "dim-" + re.sub(r"[^a-z0-9]+", "-", crux["dim"].lower()).strip("-")
            vchips = f'<i class="vchip" data-tip="{escape_html(translate_ui("value question"))}" tabindex="0"></i>' * crux["value"] or f'<span class="muted">{translate_ui("none")}</span>'
            html_parts.append(f'<tr><td><a href="#{anchor}">{escape_html(crux["dim"])}</a></td><td class="num">{crux["settled"]}</td><td>{chips}</td>'
                       f'<td>{vchips}</td></tr>')
        html_parts.append("</tbody></table>" + legend([(status, status_colors[status]) for status in STATUS] + [("value question", "var(--value)")]) + "</figure>")
    if evidence_requests is not None:
        html_parts.append(requests_html(evidence_requests))
    html_parts.append("</section>")
    return "".join(html_parts)


def requests_html(evidence_requests: Sequence[Request]) -> str:
    """One card per unmet Evidence Request; the text is shown as the state file has it."""
    head = (f'<figure class="wide" id="requests"><figcaption><b>{escape_html(translate_ui("req_title"))}</b>'
            f'<span>{escape_html(translate_ui("req_sub"))}</span></figcaption>')
    if not evidence_requests:
        return head + f'<p class="muted">{escape_html(translate_ui("req_none"))}</p></figure>'
    status_colors = {"open": "var(--critical)", "unavailable": "var(--muted)", "partial": "var(--warning)"}
    cards = []
    for request in evidence_requests:
        base = next((field for field in translate_ui("req_priority") if request["priority"].lower().startswith(field)), "")
        priority = (translate_ui("req_priority")[base] + request["priority"][len(base):]) if base else request["priority"]
        fields = "".join(f'<dt>{escape_html(translate_ui("req_fields")[field])}</dt><dd>{escape_html(request[field])}</dd>' for field in translate_ui("req_fields") if request[field])
        cards.append(f'<div class="req" style="--c:{status_colors[request["status"]]}"><div class="rh"><b>{escape_html(" + ".join(request["ids"]))}</b>'
                     f'<span class="rs">{escape_html(translate_ui("req_status")[request["status"]])}</span>'
                     + (f'<span class="rp">{escape_html(priority)}</span>' if priority else "") + f'</div><dl>{fields}</dl></div>')
    return head + "".join(cards) + "</figure>"


# ---------- Judge's figures ----------

SERIES = [f"var(--s{i})" for i in range(1, 9)]


def as_evidence_ids(value: str | list[str] | None) -> list[str]:
    """Returns the Evidence IDs as a list: a list as given, a single ID wrapped, or an empty list for none."""
    return value if isinstance(value, list) else ([value] if value else [])


def figure_evidence_ids(figure: Figure) -> set[str]:
    """Every Evidence ID a figure cites: its series, plus caption_evidence (sources of numbers in the caption)."""
    evidence_ids = {evidence_id for series in figure.get("series", []) for evidence_entry in (series.get("evidence", []) if figure.get("type") == "bar" else [series.get("evidence")]) for evidence_id in as_evidence_ids(evidence_entry)}
    return evidence_ids | set(as_evidence_ids(figure.get("caption_evidence")))


def check_figure(figure: Figure, evidence_by_id: Mapping[str, Evidence]) -> bool:
    """Returns whether a figure is valid, recording a problem for each fault found: missing fields, a wrong type, or series and Evidence entries that do not match."""
    figure_id = figure.get("id", "?")
    is_valid = True
    for field in ("id", "title", "type", "series"):
        if field not in figure:
            problems.append(f"FIGURE {figure_id}: missing '{field}'")
            is_valid = False
    if not is_valid:
        return False
    if figure["type"] not in ("bar", "line"):
        problems.append(f"FIGURE {figure_id}: type must be bar or line")
        return False
    for series in figure["series"]:
        if figure["type"] == "bar":
            if len(series.get("values", [])) != len(figure.get("categories", [])):
                problems.append(f"FIGURE {figure_id}: series '{series.get('name')}' has {len(series.get('values', []))} values for {len(figure.get('categories', []))} categories")
                is_valid = False
            evidence_entries = series.get("evidence", [])
            if len(evidence_entries) != len(series.get("values", [])):
                problems.append(f"FIGURE {figure_id}: series '{series.get('name')}' needs one evidence entry per value")
                is_valid = False
            cited_ids = [evidence_id for entry in evidence_entries for evidence_id in as_evidence_ids(entry)]
            for value, entry in zip(series.get("values", []), evidence_entries, strict=False):
                if value is not None and not as_evidence_ids(entry):
                    problems.append(f"FIGURE {figure_id}: a value in '{series.get('name')}' cites no Evidence")
        else:
            if not series.get("points"):
                problems.append(f"FIGURE {figure_id}: line series '{series.get('name')}' has no points")
                is_valid = False
            cited_ids = as_evidence_ids(series.get("evidence"))
            if not cited_ids:
                problems.append(f"FIGURE {figure_id}: series '{series.get('name')}' cites no Evidence")
        for evidence_id in cited_ids:
            if evidence_id not in evidence_by_id:
                problems.append(f"FIGURE {figure_id}: {evidence_id} does not exist")
            elif evidence_by_id[evidence_id]["audit"] in ("failed", "not audited"):
                problems.append(f"FIGURE {figure_id}: {evidence_id} {'failed the Audit' if evidence_by_id[evidence_id]['audit'] == 'failed' else 'was never audited'}")
    for evidence_id in as_evidence_ids(figure.get("caption_evidence")):
        if evidence_id not in evidence_by_id:
            problems.append(f"FIGURE {figure_id}: caption_evidence {evidence_id} does not exist")
            is_valid = False
    if is_valid:
        check_values(figure, evidence_by_id)
        check_caption(figure, evidence_by_id)
    return is_valid


COMPUTED = re.compile(r"comput|calculat|izračun|derived|[=×÷]|\d\s*[-+*/]\s*\(?\d", re.I)  # a note that shows arithmetic


def check_values(figure: Figure, evidence_by_id: Mapping[str, Evidence]) -> None:
    """The NUMBER check of a figure: each bar value, and each line point's y value, must be in the Evidence it
    cites (Quote, Translation or Context), rounded to the value's precision and allowing for the unit. A value
    that is the result of a calc the note names passes; otherwise, when the note shows a computation, it is
    reported as computed rather than as wrong. A zero is not checked."""
    unit = figure.get("unit", "")
    note = figure.get("note", "")
    calcs: list[Any] = []
    for evidence_id in dict.fromkeys(re.findall(EVIDENCE_ID_PATTERN, note)):
        if evidence_id not in evidence_by_id or evidence_by_id[evidence_id]["kind"] != "calc":
            continue
        if evidence_by_id[evidence_id]["audit"] in ("failed", "not audited"):
            problems.append(f"FIGURE {figure['id']}: {evidence_id} in its note {'failed the Audit' if evidence_by_id[evidence_id]['audit'] == 'failed' else 'was never audited'}")
        else:
            calcs += evidence_by_id[evidence_id]["calc_result"]
    for series in figure["series"]:
        if figure["type"] == "bar":
            pairs = [(value, as_evidence_ids(entry)) for value, entry in zip(series.get("values", []), series.get("evidence", []), strict=False)]
        else:
            pairs = [(point[1], as_evidence_ids(series.get("evidence"))) for point in series.get("points", []) if len(point) > 1]
        for value, cited_ids in pairs:
            known = [evidence_id for evidence_id in cited_ids if evidence_id in evidence_by_id]
            if not known or isinstance(value, bool) or not isinstance(value, (int, float)) or value == 0:
                continue
            if numcheck.value_matches(value, unit, [number for evidence_id in known for number in evidence_by_id[evidence_id]["numbers"]] + calcs):
                continue
            if COMPUTED.search(note):
                problems.append(f"FIGURE {figure['id']}: {value} is computed (see its note), in none of {', '.join(known)}; "
                                "name in note a calc that states it, or list this line in your reply")
            else:
                problems.append(f"FIGURE {figure['id']}: {value} is in none of {', '.join(known)}")


NUMBER_PATTERN = r"(?<![\w.,])(\d{1,3}(?:[.,\u202f ]\d{3}(?!\d))+|\d+)(?:[.,](\d+))?(?:\s?(%))?"


def number_values(text: str | None) -> set[tuple[float, bool]]:
    """Numbers in a text, read both as 1,234.5 and as 1.234,5; each with whether it was a percentage."""
    numbers: set[tuple[float, bool]] = set()
    for match in re.finditer(NUMBER_PATTERN, text or ""):
        whole, frac, is_percent = match.group(1), match.group(2), bool(match.group(3))
        digits = re.sub(r"[.,\u202f ]", "", whole)
        candidates = {float(digits + ("." + frac if frac else ""))}
        if re.fullmatch(r"\d{1,3}[.,]\d{3}", whole) and not frac:  # "1,195" may also be a decimal
            candidates.add(float(whole.replace(",", ".")))
        numbers |= {(round(candidate, 2), is_percent) for candidate in candidates}
    return numbers


def check_caption(figure: Figure, evidence_by_id: Mapping[str, Evidence]) -> None:
    """Flag rates and amounts in a caption that are not in the figure's data, its note (where computations
    are shown), or the quotes of its Evidence and caption_evidence."""
    data: set[float] = set()
    for series in figure["series"]:
        values = series.get("values", []) if figure["type"] == "bar" else [coordinate for point in series.get("points", []) for coordinate in point]
        data |= {round(float(number), 2) for number in values if number is not None}
    cited_ids = figure_evidence_ids(figure)
    quoted = {number for evidence_id in cited_ids if evidence_id in evidence_by_id for number, _ in number_values(evidence_by_id[evidence_id]["quote"] + " " + evidence_by_id[evidence_id]["translation"])}
    known = data | quoted | {number for number, _ in number_values(figure.get("note", ""))}
    known |= {round(number * scale, 2) for number in known for scale in (100, 1000, 1e6, 0.001)}
    seen: dict[float, bool] = {}
    for number, is_percent in number_values(figure.get("caption", "")):
        seen[number] = is_percent or seen.get(number, False)
    for number, is_percent in sorted(seen.items()):
        if (is_percent or number >= 100) and not (1900 <= number <= 2100 and number.is_integer()) and number not in known:
            problems.append(f"CAPTION {figure['id']}: {format_full_number(number)}{'%' if is_percent else ''} is in the caption but not in the figure's data, its note "
                            "or its Evidence quotes; check it against the chart, and cite its source in caption_evidence or show the computation in note")



def bar_chart(figure: Figure) -> str:
    """Returns the SVG of a bar chart figure."""
    categories, series = figure["categories"], figure["series"]
    values = [value for series_item in series for value in series_item["values"] if value is not None]
    high = max(values + [0])
    low = min(values + [0])
    ticks = nice_ticks(low, high)
    low, high = ticks[0], ticks[-1]
    series_count = len(series)
    bar_height, bar_gap, group_gap = 18, 2, 18
    label_width = min(220, 8 + 7 * max(len(category) for category in categories))
    width, top = 680, 6
    plot_width = width - label_width - 70
    group_height = series_count * bar_height + (series_count - 1) * bar_gap
    height = top + len(categories) * (group_height + group_gap) + 24
    scale_x = lambda value: label_width + plot_width * (value - low) / (high - low)  # noqa: E731
    svg_parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" aria-label="{escape_html(figure["title"])}">']
    for tick in ticks:
        svg_parts.append(f'<line x1="{scale_x(tick):.1f}" x2="{scale_x(tick):.1f}" y1="{top}" y2="{height - 22}" class="grid"/>'
                   f'<text x="{scale_x(tick):.1f}" y="{height - 6}" class="tick" text-anchor="middle">{format_number(tick)}</text>')
    for category_index, category in enumerate(categories):
        group_top = top + category_index * (group_height + group_gap)
        svg_parts.append(f'<text x="{label_width - 8}" y="{group_top + group_height / 2 + 4}" class="lab" text-anchor="end">{escape_html(category)}</text>')
        for series_index, series_item in enumerate(series):
            value = series_item["values"][category_index]
            bar_top = group_top + series_index * (bar_height + bar_gap)
            if value is None:
                svg_parts.append(f'<text x="{scale_x(0) + 4:.1f}" y="{bar_top + bar_height / 2 + 4}" class="tick">{translate_ui("no_figure")}</text>')
                continue
            bar_left, bar_right = sorted((scale_x(0), scale_x(value)))
            bar_width = max(bar_right - bar_left, 1)
            radius = min(4, bar_width / 2)
            # rounded data-end, square at baseline
            if value >= 0:
                path_data = f"M{bar_left:.1f},{bar_top}h{bar_width - radius:.1f}a{radius},{radius} 0 0 1 {radius},{radius}v{bar_height - 2 * radius}a{radius},{radius} 0 0 1 -{radius},{radius}h-{bar_width - radius:.1f}z"
            else:
                path_data = f"M{bar_right:.1f},{bar_top}h-{bar_width - radius:.1f}a{radius},{radius} 0 0 0 -{radius},{radius}v{bar_height - 2 * radius}a{radius},{radius} 0 0 0 {radius},{radius}h{bar_width - radius:.1f}z"
            cited_ids = ", ".join(as_evidence_ids(series_item["evidence"][category_index]))
            tooltip = f"{category}{' · ' + series_item['name'] if series_count > 1 else ''}: {format_full_number(value)} {figure.get('unit', '')} — {cited_ids}"
            svg_parts.append(f'<path d="{path_data}" fill="{SERIES[series_index % 8]}" data-tip="{escape_html(tooltip)}" data-ev="{escape_html(cited_ids)}" tabindex="0"/>')
            label_x = (bar_right + 6) if value >= 0 else (bar_left - 6)
            svg_parts.append(f'<text x="{label_x:.1f}" y="{bar_top + bar_height / 2 + 4}" class="val" text-anchor="{"start" if value >= 0 else "end"}">{format_full_number(value)}</text>')
    svg_parts.append(f'<line x1="{scale_x(0):.1f}" x2="{scale_x(0):.1f}" y1="{top}" y2="{height - 22}" class="axis"/></svg>')
    legend_html = legend([(series_item["name"], SERIES[series_index % 8]) for series_index, series_item in enumerate(series)]) if series_count > 1 else ""
    table_html = table(["Category"] + [series_item["name"] + translate_ui("evidence_col") for series_item in series],
               [[category] + [f"{format_full_number(series_item['values'][series_index])} ({', '.join(as_evidence_ids(series_item['evidence'][series_index]))})" for series_item in series] for series_index, category in enumerate(categories)])
    return "".join(svg_parts) + legend_html + table_html


def line_chart(figure: Figure) -> str:
    """Returns the SVG of a line chart figure."""
    series = figure["series"]
    x_values = [point[0] for series_item in series for point in series_item["points"]]
    y_values = [point[1] for series_item in series for point in series_item["points"]]
    x_ticks, y_ticks = nice_ticks(min(x_values), max(x_values), tick_count=6), nice_ticks(min(y_values + [0]), max(y_values))
    width, height, left, top, bottom = 680, 320, 56, 10, 44
    right_margin = 24 + 7 * max(len(series_item["name"]) for series_item in series) if len(series) <= 4 else 24
    scale_x = lambda value: left + (width - left - right_margin) * (value - x_ticks[0]) / (x_ticks[-1] - x_ticks[0])  # noqa: E731
    scale_y = lambda value: top + (height - top - bottom) * (1 - (value - y_ticks[0]) / (y_ticks[-1] - y_ticks[0]))  # noqa: E731
    svg_parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" aria-label="{escape_html(figure["title"])}">']
    for value in y_ticks:
        svg_parts.append(f'<line x1="{left}" x2="{width - right_margin}" y1="{scale_y(value):.1f}" y2="{scale_y(value):.1f}" class="grid"/>'
                   f'<text x="{left - 6}" y="{scale_y(value) + 4:.1f}" class="tick" text-anchor="end">{format_number(value)}</text>')
    for value in x_ticks:
        svg_parts.append(f'<text x="{scale_x(value):.1f}" y="{height - bottom + 16}" class="tick" text-anchor="middle">{format_number(value)}</text>')
    svg_parts.append(f'<line x1="{left}" x2="{width - right_margin}" y1="{scale_y(y_ticks[0]):.1f}" y2="{scale_y(y_ticks[0]):.1f}" class="axis"/>')
    if figure.get("x_label"):
        svg_parts.append(f'<text x="{(left + width - right_margin) / 2}" y="{height - 6}" class="tick" text-anchor="middle">{escape_html(figure["x_label"])}</text>')
    if figure.get("y_label"):
        svg_parts.append(f'<text x="{left}" y="{top - 0}" class="tick" dy="-0" transform="translate(-44 {height / 2}) rotate(-90 {left} {top})" text-anchor="middle">{escape_html(figure["y_label"])}</text>')
    end_labels = []
    for series_index, series_item in enumerate(series):
        points = sorted(series_item["points"])
        path_commands = []
        for point_index, (x_value, y_value) in enumerate(points):
            if point_index and series_item.get("step"):
                path_commands.append(f"L{scale_x(x_value):.1f},{scale_y(points[point_index - 1][1]):.1f}")
            path_commands.append(f"{'L' if point_index else 'M'}{scale_x(x_value):.1f},{scale_y(y_value):.1f}")
        color = SERIES[series_index % 8]
        svg_parts.append(f'<path d="{"".join(path_commands)}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')
        cited_ids = ", ".join(as_evidence_ids(series_item.get("evidence")))
        for x_value, y_value in points:
            tooltip = f"{series_item['name']} · {figure.get('x_label', 'x')} {format_full_number(x_value)}: {format_full_number(y_value)} {figure.get('unit', '')} — {cited_ids}"
            svg_parts.append(f'<circle cx="{scale_x(x_value):.1f}" cy="{scale_y(y_value):.1f}" r="4" fill="{color}" class="dot"/>'
                       f'<circle cx="{scale_x(x_value):.1f}" cy="{scale_y(y_value):.1f}" r="11" fill="transparent" data-tip="{escape_html(tooltip)}" data-ev="{escape_html(cited_ids)}" tabindex="0"/>')
        end_labels.append([scale_y(points[-1][1]), scale_x(points[-1][0]), series_item["name"], color])
    if len(series) <= 4:  # direct end labels with leader lines, spread to avoid collisions
        end_labels.sort()
        for point_index in range(1, len(end_labels)):
            end_labels[point_index][0] = max(end_labels[point_index][0], end_labels[point_index - 1][0] + 15)
        for label_y, end_x, name, _color in end_labels:
            end_y = scale_y([point for series_item in series if series_item["name"] == name for point in sorted(series_item["points"])][-1][1])
            svg_parts.append(f'<line x1="{end_x + 6:.1f}" y1="{end_y:.1f}" x2="{width - right_margin + 8}" y2="{label_y:.1f}" class="leader"/>'
                       f'<text x="{width - right_margin + 12}" y="{label_y + 4:.1f}" class="lab">{escape_html(name)}</text>')
    svg_parts.append("</svg>")
    legend_html = legend([(series_item["name"], SERIES[point_index % 8]) for point_index, series_item in enumerate(series)]) if len(series) > 1 else ""
    table_rows = [[series_item["name"], format_full_number(x_value), format_full_number(y_value), ", ".join(as_evidence_ids(series_item.get("evidence")))] for series_item in series for x_value, y_value in sorted(series_item["points"])]
    return "".join(svg_parts) + legend_html + table(["Series", figure.get("x_label", "x"), figure.get("y_label", "y"), "Evidence"], table_rows)


def figure_html(figure: Figure, evidence_by_id: Mapping[str, Evidence]) -> str:
    """Returns the HTML of a figure: its chart, caption, unit, note and the Evidence it cites."""
    body = bar_chart(figure) if figure["type"] == "bar" else line_chart(figure)
    body = re.sub(r"(<svg.*?</svg>)", r'<div class="cw">\1</div>', body, count=1, flags=re.S)
    evidence_ids = sorted(figure_evidence_ids(figure))
    sources = ", ".join(f'<a href="{EVIDENCE_FOLDER}/{evidence_id}.md" data-ev="{evidence_id}">{evidence_id}</a>' + (f' <span class="flag">{translate_ui(evidence_by_id[evidence_id]["audit"])}</span>' if evidence_id in evidence_by_id and evidence_by_id[evidence_id]["audit"] != "passed" else "") for evidence_id in evidence_ids)
    unit = f' <span class="unit">{escape_html(figure["unit"])}</span>' if figure.get("unit") else ""
    note = f'<p class="note">{escape_html(figure["note"])}</p>' if figure.get("note") else ""
    return (f'<figure class="fig" id="fig-{escape_html(figure["id"])}"><figcaption><b>{escape_html(figure["title"])}</b>{unit}'
            f'<span>{escape_html(figure.get("caption", ""))}</span></figcaption>{body}{note}<p class="src">{translate_ui("evidence_label")}: {sources}</p></figure>')


# ---------- page ----------

CSS = """
:root{color-scheme:light;--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--muted:#898781;--grid:#e1e0d9;--axis:#c3c2b7;--ring:rgba(11,11,11,.10);
--s1:#2a78d6;--s2:#eb6834;--s3:#1baf7a;--s4:#eda100;--s5:#e87ba4;--s6:#008300;--s7:#6250d6;--s8:#e34948;
--pro:#2a78d6;--con:#eb6834;--seq-a:#1c5cab;--seq-b:#3987e5;--seq-c:#6da7ec;--seq-d:#9ec5f4;--none:#d6d5ce;
--good:#0ca30c;--warning:#fab219;--critical:#d03b3b;--st-settled:#52514e;--st-open:#c3c2b7;--value:#6250d6;--link:#1c5cab}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);
--s1:#3987e5;--s2:#d95926;--s3:#199e70;--s4:#c98500;--s5:#d55181;--s6:#0ca30c;--s7:#9085e9;--s8:#e66767;
--pro:#3987e5;--con:#d95926;--seq-a:#86b6ef;--seq-b:#3987e5;--seq-c:#256abf;--seq-d:#184f95;--none:#383835;--st-settled:#c3c2b7;--st-open:#52514e;--value:#9085e9;--link:#86b6ef}}
:root[data-theme="dark"]{color-scheme:dark;--page:#0d0d0d;--surface:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--grid:#2c2c2a;--axis:#383835;--ring:rgba(255,255,255,.10);
--s1:#3987e5;--s2:#d95926;--s3:#199e70;--s4:#c98500;--s5:#d55181;--s6:#0ca30c;--s7:#9085e9;--s8:#e66767;
--pro:#3987e5;--con:#d95926;--seq-a:#86b6ef;--seq-b:#3987e5;--seq-c:#256abf;--seq-d:#184f95;--none:#383835;--st-settled:#c3c2b7;--st-open:#52514e;--value:#9085e9;--link:#86b6ef}
*{box-sizing:border-box}html{background:var(--page)}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:960px;margin:0 auto;padding:32px 16px 80px}
header.top{margin-bottom:32px}header.top .kicker{color:var(--muted);font-size:13px;letter-spacing:.04em;text-transform:uppercase}
header.top h1{font-size:28px;line-height:1.25;margin:6px 0 12px;text-wrap:balance}
header.top .motion{color:var(--ink2);font-size:14px;margin:0 0 12px}header.top .motion span{color:var(--muted);display:block;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
header.top .meta{color:var(--ink2);font-size:14px}
.notice{border-left:3px solid var(--axis);padding:8px 14px;color:var(--ink2);margin:16px 0}
nav.toc{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:14px;margin:12px 0 0}
.tabbed nav.toc{position:relative;flex-wrap:nowrap;gap:0;margin-top:20px;overflow-x:auto;scrollbar-width:thin;box-shadow:inset 0 -1px var(--grid)}
.tabbed nav.toc a{flex:none;padding:8px 14px;white-space:nowrap;text-decoration:none;color:var(--ink2);border-bottom:2px solid transparent}
.tabbed nav.toc a:hover{color:var(--ink)}.tabbed nav.toc a[aria-selected="true"]{color:var(--ink);font-weight:600;border-bottom-color:var(--link)}
.tabbed nav.toc a:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
.tabbed header.top{margin-bottom:0}.panel:focus{outline:none}.panel:focus-visible{outline:2px solid var(--axis);outline-offset:8px}
.tabbed nav.toc .jump{display:none}
@media print{nav.toc,#tip,dialog{display:none!important}.panel[hidden]{display:block!important}}  /* !important: beats the [hidden] rule and the tip's inline display */
a{color:var(--link)}h2{font-size:22px;margin:48px 0 8px}h3{font-size:18px;margin:36px 0 8px;scroll-margin-top:16px}
.lede{color:var(--ink2);margin-top:0}
/* section 2: a jump list, then one card per Dimension. The bar is neutral ink, never a Side's colour (the Report is verdict-free) */
.dimjump ol{list-style:none;margin:12px 0 8px;padding:0;display:flex;flex-wrap:wrap;gap:6px 8px;font-size:14px;line-height:1.4}
.dimjump a{display:inline-block;max-width:100%;padding:4px 10px;border:1px solid var(--ring);border-radius:14px;background:var(--surface);color:var(--ink);text-decoration:none}
.dimjump a:hover{border-color:var(--ink2)}.dimjump a:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.dnum{color:var(--muted);font-weight:600;font-variant-numeric:tabular-nums;margin-right:2px}
section.dim{background:var(--surface);border:1px solid var(--ring);border-top:4px solid var(--ink2);border-radius:10px;padding:2px 20px 8px;margin:24px 0;scroll-margin-top:16px}
section.dim h3{font-size:24px;line-height:1.3;margin:16px 0 8px}section.dim figure{background:var(--page)}
section.dim p:has(>.blabel){margin:20px 0 4px}section.dim p:has(>.blabel:only-child)+ul{margin-top:0}
.blabel{display:block;font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--ink2)}
@media (max-width:560px){section.dim{padding:2px 14px 6px}section.dim h3{font-size:21px}}
@media print{section.dim h3{break-after:avoid}}
figure{margin:20px 0;background:var(--surface);border:1px solid var(--ring);border-radius:10px;padding:16px 16px 10px}
figcaption{display:flex;flex-direction:column;gap:2px;margin-bottom:10px}figcaption span{color:var(--ink2);font-size:14px}
.unit{color:var(--muted);font-size:13px;font-weight:400}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}.grid2 figure{margin:0}
@media (max-width:760px){.grid2{grid-template-columns:1fr}}
svg.chart{width:100%;height:auto;display:block;overflow:visible}.cw{overflow-x:auto}.cw svg.chart{min-width:520px}
svg .grid{stroke:var(--grid);stroke-width:1}svg .axis{stroke:var(--axis);stroke-width:1}svg .leader{stroke:var(--axis);stroke-width:1}
svg text{fill:var(--ink2);font-size:13px}svg .tick{fill:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
svg .val{fill:var(--ink);font-size:12px;font-variant-numeric:tabular-nums}svg .num{font-variant-numeric:tabular-nums}
svg .dot{stroke:var(--surface);stroke-width:2}
svg [data-tip]{cursor:pointer;outline:none}svg rect[data-tip]:hover,svg path[data-tip]:hover,svg [data-tip]:focus{opacity:.8}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--ink2);margin:8px 0 4px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
details.tv{font-size:13px;margin-top:6px}details.tv summary{color:var(--muted);cursor:pointer}
table{border-collapse:collapse;width:100%;font-size:14px;margin:10px 0}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--ink2);font-weight:600}td.num{font-variant-numeric:tabular-nums}
.ib{display:inline-grid;place-items:center;width:18px;height:18px;margin-left:8px;border-radius:50%;border:1px solid var(--axis);background:none;color:var(--ink2);font:italic 600 12px/1 Georgia,serif;cursor:pointer;vertical-align:2px;padding:0}.ib:hover,.ib:focus-visible{border-color:var(--ink2);color:var(--ink)}
.infopop{max-width:min(560px,calc(100vw - 32px));max-height:80vh;overflow:auto;padding:16px 20px;border:1px solid var(--ring);border-radius:10px;background:var(--surface);color:var(--ink);font-size:14px;font-weight:400;line-height:1.5;box-shadow:0 8px 32px rgba(0,0,0,.25)}
.infopop::backdrop{background:rgba(0,0,0,.3)}.infopop .ih{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}.infopop .ix{background:none;border:0;font-size:22px;color:var(--ink2);cursor:pointer;padding:0 4px}
.infopop dl{margin:8px 0}.infopop dt{font-weight:600;margin-top:8px}.infopop dd{margin:2px 0 0;color:var(--ink2)}.infopop p{margin:6px 0;color:var(--ink2)}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:16px 0}
.tile{background:var(--surface);border:1px solid var(--ring);border-radius:10px;padding:14px 16px;display:flex;flex-direction:column;gap:2px}
.tl{font-size:13px;color:var(--ink2)}.tv2{font-size:28px;font-weight:600}.tv2 small{font-size:14px;font-weight:400;color:var(--ink2)}.ts{font-size:13px;color:var(--ink2)}
@media (max-width:560px){.tiles{grid-template-columns:1fr}}
.cruxmap td:first-child{width:38%}.chip,.vchip{display:inline-block;width:14px;height:14px;border-radius:50%;margin:2px 4px 0 0;vertical-align:middle}
.chip{background:var(--c);cursor:pointer}.vchip{border:2px solid var(--value)}
.muted{color:var(--muted);font-size:13px}
.req{border-left:3px solid var(--c);padding:10px 0 4px 12px;margin:0 0 12px}.req+.req{border-top:1px solid var(--grid);padding-top:12px}
.rh{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:baseline;overflow-wrap:anywhere}.rs,.rp{font-size:13px;color:var(--ink2)}.rs{font-weight:600}
.req dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:8px 0 0;font-size:14px}
.req dt{color:var(--ink2);font-weight:600}.req dd{margin:0;overflow-wrap:anywhere}
@media (max-width:560px){.req dl{grid-template-columns:1fr;gap:0}.req dd{margin-bottom:6px}}
.note{font-size:13px;color:var(--ink2);margin:6px 0 0}.src{font-size:13px;color:var(--ink2);margin:6px 0 0}
.flag{font-size:11px;padding:1px 6px;border-radius:8px;border:1px solid var(--axis);color:var(--ink2)}
article table{display:block;overflow-x:auto}
article blockquote{margin:12px 0;padding:4px 14px;border-left:3px solid var(--axis);color:var(--ink2)}
a.ev{white-space:nowrap;font-size:.9em}
.conv{display:flex;flex-direction:column;gap:14px;margin:12px 0 8px}
.turn{display:flex;flex-direction:column;gap:3px;max-width:80%;align-self:flex-start}.turn.con{align-self:flex-end;align-items:flex-end}
@media (max-width:560px){.turn{max-width:94%}}
.turn .who{font-size:12px;font-weight:600;color:var(--ink2);text-transform:uppercase;letter-spacing:.04em}
.turn .bubble{background:var(--surface);border:1px solid var(--ring);border-left:3px solid var(--pro);border-radius:4px 12px 12px 12px;padding:8px 14px}
.turn.con .bubble{border-left:1px solid var(--ring);border-right:3px solid var(--con);border-radius:12px 4px 12px 12px}
.turn .bubble p{margin:4px 0}.turn .ids{font-size:12px;color:var(--muted)}
.turn .flag{margin-left:4px;cursor:help}
.status{font-size:12px;padding:1px 8px;border-radius:10px;border:1px solid var(--axis);white-space:nowrap}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--page);font-size:13px;padding:6px 9px;border-radius:6px;max-width:320px;display:none;z-index:9}
dialog{max-width:680px;width:calc(100% - 32px);border:1px solid var(--ring);border-radius:12px;background:var(--surface);color:var(--ink);padding:20px}
dialog::backdrop{background:rgba(0,0,0,.4)}dialog h4{margin:0 0 4px;font-size:17px}dialog .m{color:var(--ink2);font-size:13px;margin-bottom:12px}
dialog blockquote{margin:8px 0;padding:4px 12px;border-left:3px solid var(--axis)}dialog .lang{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
dialog dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 12px;font-size:14px;margin:12px 0 0}dialog dt{color:var(--ink2)}dialog dd{margin:0}
dialog button{float:right;background:none;border:1px solid var(--axis);color:var(--ink);border-radius:6px;padding:2px 10px;cursor:pointer}
"""

JS = """
const EV=JSON.parse(document.getElementById('evdata').textContent);
const L=JSON.parse(document.getElementById('uidata').textContent);
const tip=document.getElementById('tip');
function showTip(el,x,y){tip.textContent=el.dataset.tip;tip.style.display='block';const r=tip.getBoundingClientRect();
 tip.style.left=Math.min(x+12,innerWidth-r.width-8)+'px';tip.style.top=Math.max(y-r.height-10,8)+'px';}
document.addEventListener('mousemove',e=>{const el=e.target.closest('[data-tip]');if(el)showTip(el,e.clientX,e.clientY);else tip.style.display='none';});
document.addEventListener('focusin',e=>{const el=e.target.closest('[data-tip]');if(el){const r=el.getBoundingClientRect();showTip(el,r.right,r.top);}});
document.addEventListener('focusout',()=>tip.style.display='none');
const dlg=document.getElementById('evdlg');
function escape_html(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function openEv(id){const e=EV[id];if(!e)return false;
 const q=e.quote?`<div class="lang">${L.quote}</div><blockquote>${escape_html(e.quote).replace(/\\n/g,'<br>')}</blockquote>`:'';
 const t=e.translation?`<div class="lang">${L.translation}</div><blockquote>${escape_html(e.translation).replace(/\\n/g,'<br>')}</blockquote>`:'';
 const row=(k,v)=>v?`<dt>${k}</dt><dd>${escape_html(v)}</dd>`:'';
 dlg.innerHTML=`<button onclick="this.closest('dialog').close()">${L.close}</button><h4>${escape_html(id)}: ${escape_html(e.title)}</h4>
 <div class="m">${escape_html(e.publisher)}${e.published?' · '+escape_html(e.published):''}${e.url?` · <a href="${escape_html(e.url)}" target="_blank" rel="noopener">${L.source}</a>`:''}${e.archive_url?` · <a href="${escape_html(e.archive_url)}" target="_blank" rel="noopener">${L.archived}</a>`:''} · <a href="${escape_html(L.evdir)}/${escape_html(id)}.md">${L.file}</a></div>${q}${t}
 <dl>${row(L.audit,L.results[e.audit]||e.audit)}${row(L.tier,e.tier)}${row(L.found,e.found)}${row(L.supports,e.supports)}${row(L.cherry,e.cherry)}${row(L.funder,e.funder)}${row(L.notes,e.notes)}</dl>`;
 dlg.showModal();return true;}
document.addEventListener('click',e=>{const a=e.target.closest('[data-ev]');if(!a)return;const id=a.dataset.ev.split(',')[0].trim();
 if(openEv(id))e.preventDefault();});
document.addEventListener('keydown',e=>{if(e.key==='Enter'){const a=e.target.closest('svg [data-ev]');if(a)openEv(a.dataset.ev.split(',')[0].trim());}});
dlg.addEventListener('click',e=>{if(e.target===dlg)dlg.close();});
// Tabs: without this script the page is one stacked page and the nav is a jump menu.
const nav=document.querySelector('nav.toc');
const tabs=[...nav.querySelectorAll('a:not(.jump)')];
const keys=tabs.map(a=>a.getAttribute('href').slice(1));
const panels=keys.map(k=>document.getElementById('panel-'+k));
document.documentElement.classList.add('tabbed');
nav.setAttribute('role','tablist');
keys.forEach((k,i)=>{const a=tabs[i],p=panels[i];a.id='tab-'+k;a.setAttribute('role','tab');a.setAttribute('aria-controls',p.id);
 p.setAttribute('role','tabpanel');p.setAttribute('aria-labelledby',a.id);p.tabIndex=0;
 // the jump menu's target for #<key> would make the browser scroll past the tab bar
 const t=document.getElementById(k);if(t)t.removeAttribute('id');});
let cur=-1;
function show(i){cur=i;tabs.forEach((a,j)=>{a.setAttribute('aria-selected',String(i===j));a.tabIndex=i===j?0:-1;panels[j].hidden=i!==j;});
 const a=tabs[i];if(a.offsetLeft<nav.scrollLeft||a.offsetLeft+a.offsetWidth>nav.scrollLeft+nav.clientWidth)nav.scrollLeft=a.offsetLeft-16;}
// a hash names a tab, or an element inside a panel (el); i is the panel to open, -1 if neither
function locate(h){const i=keys.indexOf(h);if(i>=0||!h)return {el:null,i};let el=null;try{el=document.getElementById(decodeURIComponent(h));}catch(_){}
 const p=el&&el.closest('.panel');return {el,i:p?panels.indexOf(p):-1};}
function route(){const t=locate(location.hash.slice(1));show(t.i<0?0:t.i);if(t.el)t.el.scrollIntoView();}
// open a tab as a new history entry (back/forward return to it)
function select(i){if(i!==cur){history.pushState(null,'','#'+keys[i]);show(i);}}
nav.addEventListener('click',e=>{const a=e.target.closest('[role=tab]');if(!a)return;e.preventDefault();select(tabs.indexOf(a));});
nav.addEventListener('keydown',e=>{const i=tabs.indexOf(e.target);if(i<0)return;
 const j={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i-1+tabs.length)%tabs.length,Home:0,End:tabs.length-1}[e.key];
 if(j===undefined)return;e.preventDefault();select(j);tabs[j].focus();});
// an in-page link to a tab opens it at the top; a link into another panel opens that panel first, so the browser can scroll to it
document.addEventListener('click',e=>{const a=e.target.closest('a[href^="#"]');if(!a||nav.contains(a))return;
 const t=locate(a.getAttribute('href').slice(1));if(t.i<0)return;
 if(!t.el){e.preventDefault();select(t.i);if(nav.getBoundingClientRect().top<0)nav.scrollIntoView();}
 else if(t.i!==cur)show(t.i);},true);
addEventListener('popstate',route);
route();
if(keys.includes(location.hash.slice(1)))scrollTo(0,0);  // undo the browser's jump to the old target on load
"""


def link_evidence_ids(markdown_text: str) -> str:
    # bare IDs become links; already-linked IDs ([E-…](../agent/evidence/E-….md)) are left alone
    """Returns the Markdown with each bare Evidence ID turned into a link to its file."""
    return re.sub(rf"(?<![\[/\w-])({EVIDENCE_ID_PATTERN})(?![\]\w-])", lambda match: f"[{match.group(1)}]({EVIDENCE_FOLDER}/{match.group(1)}.md)", markdown_text)


def _dimension_heading(match: re.Match[str], *, span: tuple[int, int], section_number: str, dimensions: list[tuple[str, str, str]],
                       figures_by_dimension: dict[str, list[str]]) -> str:
    """An h3 of the body (match) with the figures of its Dimension after it; in section 2 (span) it opens a numbered card
    and is recorded in dimensions."""
    name = html.unescape(match.group(1))
    anchor = "dim-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    lead = match.group(2) or ""
    figures_html = "".join(figures_by_dimension.pop(name, []))
    if not span[0] <= match.start() < span[1]:
        return f'<h3 id="{anchor}">{match.group(1)}</h3>' + lead + figures_html
    # a Dimension: numbered from its section, and opening a card that runs to the next Dimension
    dimension_number = f"{section_number}.{len(dimensions) + 1}"
    dimensions.append((anchor, dimension_number, match.group(1)))
    lead = lead.replace("<p>", '<p class="lede">', 1)
    return f'<section class="dim" id="{anchor}"><h3><span class="dnum">{dimension_number}</span> {match.group(1)}</h3>' + lead + figures_html


def _dimension_cards(match: re.Match[str], navigation: str) -> str:
    """Section 2 with the jump list (navigation) under its heading; each card closed where the next one opens, the last at the
    section's end."""
    intro, *cards = re.split(r'(?=<section class="dim")', match.group(3))
    # inside a card, a block label opening its paragraph is a small label on its own line, so it drops the colon
    cards = [re.sub(rf"<p><strong>({LABEL_RE})</strong>:\s*", r'<p><strong class="blabel">\1</strong>', card) for card in cards]
    return match.group(1) + navigation + intro + "".join(card + "</section>" for card in cards)


def render_body(report_md: str, figures_by_dimension: dict[str, list[str]]) -> str:
    """Returns the report Markdown rendered to the HTML body, with its figures placed in their dimensions."""
    markdown_text = re.sub(r"^# .*\n", "", report_md, count=1)  # title goes in the header
    # the preamble before section 1 (date and mode line, translation note, disclaimer) is left out:
    # the page header carries the disclaimer, and a date like "17. 11. 2026" would render as a list
    markdown_text = markdown_text[markdown_text.index("\n## ") + 1:] if "\n## " in markdown_text else markdown_text
    markdown_text = re.sub(r"^(?![ \t]*[-*] |[ \t]*\d+\. )(.+)\n(?=[ \t]*(?:[-*]|\d+\.) )", r"\1\n\n", markdown_text, flags=re.M)  # lists need a blank line before them
    markdown_text = re.sub(rf"^(.+)\n(?=\*\*(?:{LABEL_RE})\*\*)", r"\1\n\n", markdown_text, flags=re.M)  # so do crux labels, or a lead paragraph swallows them
    markdown_text = link_evidence_ids(markdown_text)
    body = markdown.markdown(markdown_text, extensions=["tables", "sane_lists"])
    # Evidence links, however the Report wrote the path (evidence/… or ../agent/evidence/…), point at EVIDENCE_FOLDER
    body = re.sub(rf'<a href="(?:[\w.%-]+/)*evidence/({EVIDENCE_ID_PATTERN})\.md">', lambda match: f'<a class="ev" href="{EVIDENCE_FOLDER}/{match.group(1)}.md" data-ev="{match.group(1)}">', body)
    body = re.sub(STATUS_MARK, lambda match: f'<span class="status">{escape_html(translate_ui(STATUS_WORDS[match.group(1)]))}</span>', body)
    # only block labels ("**Settled**:"); a label word in running text (old Methodology bullets) is left as written
    body = re.sub(rf"<strong>({LABEL_RE})</strong>(?: \([^)]*\))?(?=:)", lambda match: f"<strong>{escape_html(translate_ui('label_' + LABEL_WORDS[match.group(1)]))}</strong>", body)

    # section 2: a paragraph between a Dimension heading and its first label is its lead paragraph,
    # styled as a lede, with the Dimension's figures after it
    section_two_pattern = re.compile(r"(<h2>(2)\..*?</h2>)(.*?)(?=<h2>|\Z)", re.S)  # (heading, its number, content)
    section_two = section_two_pattern.search(body)
    span, section_number = (section_two.span(), section_two.group(2)) if section_two else ((0, 0), "")
    dimensions: list[tuple[str, str, str]] = []  # (anchor, number, heading html) of section 2's Dimensions, in order
    body = re.sub(rf"<h3>(.+?)</h3>(\s*<p>(?!<strong>(?:{LABEL_RE})</strong>).*?</p>)?",
                  lambda match: _dimension_heading(match, span=span, section_number=section_number, dimensions=dimensions, figures_by_dimension=figures_by_dimension),
                  body, flags=re.S)
    if dimensions:
        # a link in a heading would nest inside the jump link, so the jump list keeps only its text
        strip_links: Callable[[str], str] = lambda heading: re.sub(r"</?a\b[^>]*>", "", heading)  # noqa: E731
        jump = "".join(f'<li><a href="#{anchor}"><span class="dnum">{number}</span> {strip_links(heading)}</a></li>' for anchor, number, heading in dimensions)
        navigation = f'<nav class="dimjump" aria-label="{escape_html(translate_ui("dim_jump"))}"><ol>{jump}</ol></nav>'
        body = section_two_pattern.sub(lambda match: _dimension_cards(match, navigation), body, count=1)
    body = re.sub(rf"<h2>((?:\d+\. )?{re.escape(translate_ui('method_word'))}\b)", r'<h2 id="methodology">\1', body, count=1)
    return body


def confrontation_html(text: str, evidence_by_id: Mapping[str, Evidence]) -> str:
    """The Confrontation tab: per Dimension, the turns as chat bubbles, Pro on the left and Con on the right.
    Evidence that did not pass the Audit carries a badge whose tooltip is the Auditor's Result."""
    html_parts = [f'<section id="confrontation"><h2>{escape_html(translate_ui("nav_confrontation"))}</h2><div class="notice">{escape_html(translate_ui("confrontation_note"))}</div>']
    for dimension_section in parse_confrontation(text):
        anchor = "conf-" + re.sub(r"[^a-z0-9]+", "-", dimension_section["dim"].lower()).strip("-")
        html_parts.append(f'<h3 id="{anchor}">{escape_html(dimension_section["dim"])}</h3><div class="conv">')
        for turn in dimension_section["turns"]:
            body = markdown.markdown(link_evidence_ids(turn["text"]))
            body = re.sub(rf'<a href="(?:[\w.%-]+/)*evidence/({EVIDENCE_ID_PATTERN})\.md">(.*?)</a>', lambda match: (
                f'<a class="ev" href="{EVIDENCE_FOLDER}/{match.group(1)}.md" data-ev="{match.group(1)}">{match.group(2)}</a>'
                + (f'<span class="flag" data-tip="{escape_html(evidence_by_id[match.group(1)]["result"] or translate_ui(evidence_by_id[match.group(1)]["audit"]))}" tabindex="0">{escape_html(translate_ui(evidence_by_id[match.group(1)]["audit"]))}</span>'
                   if match.group(1) in evidence_by_id and evidence_by_id[match.group(1)]["audit"] != "passed" else "")), body)
            cited_ids = ", ".join(turn["shown"]) + (f' · {escape_html(translate_ui("not_shown"))}: {", ".join(turn["hidden"])}' if turn["hidden"] else "")
            html_parts.append(f'<div class="turn {turn["side"].lower()}"><div class="who">{escape_html(turn["label"])}</div>'
                       f'<div class="bubble">{body}</div><div class="ids">{cited_ids}</div></div>')
        html_parts.append("</div>")
    html_parts.append("</section>")
    return "".join(html_parts)


def layout(project_folder: Path) -> tuple[Path, Path]:
    """(agent dir, outputs dir) for a project folder, its agent/ folder, or an older flat debate folder."""
    project_folder = project_folder.resolve()
    if (project_folder / "agent").is_dir():
        return project_folder / "agent", project_folder / "outputs"
    if project_folder.name == "agent":
        return project_folder, project_folder.parent / "outputs"
    return project_folder, project_folder


def main() -> None:
    """Builds the HTML report for a debate folder from the command line arguments, or the Short Report with `--short`."""
    global UI, EVIDENCE_FOLDER
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="the project folder, or its agent/ folder")
    parser.add_argument("--lang", type=str.lower, metavar="CODE", help="language code of a Translated Report to build, such as sl (default: the Report's own language)")
    parser.add_argument("--short", action="store_true", help="build the Short Report (outputs/report-short.md) instead of the Report")
    arguments = parser.parse_args()
    lang: str | None = arguments.lang
    if arguments.short:  # the Short Report has its own builder
        import short_html
        short_html.main(arguments.folder, lang=lang)
        return
    folder, output_folder = layout(arguments.folder)
    EVIDENCE_FOLDER = urllib.parse.quote(os.path.relpath(folder / "evidence", output_folder))
    suffix = f"-{lang}" if lang else ""
    pick_file = lambda name, extension, *, directory=folder: directory / f"{name}{suffix}{extension}" if (directory / f"{name}{suffix}{extension}").exists() else directory / f"{name}{extension}"  # noqa: E731
    report_path = pick_file("report", ".md", directory=output_folder)
    if lang and report_path.name == "report.md":
        print(f"report-{lang}.md missing in {output_folder}")
        return
    if not report_path.exists():
        print(f"report.md missing in {output_folder}")
        return
    report = report_path.read_text(encoding="utf-8")
    problems.extend(numcheck.check_prose(report, report_path.name, folder / "evidence"))
    motion, domain_tiers, report_language = read_motion(folder, lang=lang)
    language_code = lang or LANG_NAMES.get(report_language.lower(), "en" if not report_language else None)
    if language_code not in STRINGS:
        problems.append(f"LANG {lang or report_language}: no interface strings; using English")
        language_code = "en"
    UI = STRINGS[language_code]
    evidence_by_id = load_evidence(folder)
    for evidence in evidence_by_id.values():  # relative links are written from agent/; the page lives in outputs/
        if evidence["url"] and not re.match(r"[a-z][a-z0-9+.-]*:", evidence["url"], re.I):
            evidence["url"] = urllib.parse.quote(os.path.relpath(folder / evidence["url"], output_folder))
    claims, concessions = load_cases(folder)
    cruxes = crux_map(report)
    state_path = folder / "state.md"
    evidence_requests = unmet_requests(state_path.read_text(encoding="utf-8")) if state_path.exists() else None

    figures = []
    figures_path = pick_file("figures", ".json")
    if figures_path.exists():
        try:
            figures = json.loads(figures_path.read_text(encoding="utf-8")).get("figures", [])
        except json.JSONDecodeError as error:
            problems.append(f"FIGURE figures.json: invalid JSON — {error}")
    figures_by_dimension: dict[str, list[str]] = {}
    general: list[str] = []
    for figure in figures:
        if not check_figure(figure, evidence_by_id):
            continue
        figure_markup = figure_html(figure, evidence_by_id)
        (figures_by_dimension.setdefault(figure["dimension"], []) if figure.get("dimension") else general).append(figure_markup)
    known = {crux["dim"] for crux in cruxes}
    for dimension in list(figures_by_dimension):
        if dimension not in known:
            problems.append(f"FIGURE: dimension '{dimension}' is not a '### ' heading in section 2 of report.md; shown under Key figures")
            general += figures_by_dimension.pop(dimension)

    body = render_body(report, figures_by_dimension)
    # the Confrontation in this Report's language; a translated Report shows none until it is translated
    confrontation_path = output_folder / f"confrontation{suffix}.md"
    confrontation = confrontation_html(confrontation_path.read_text(encoding="utf-8"), evidence_by_id) if confrontation_path.exists() else ""
    title_match = re.match(r"^# (.+)$", report, re.M)
    title = title_match.group(1) if title_match else "Debate Report"
    cited = set(re.findall(EVIDENCE_ID_PATTERN, body + confrontation)) | {evidence_id for figure in figures for evidence_id in figure_evidence_ids(figure)}
    evidence_data = {evidence_id: {figures_section_html: value for figures_section_html, value in evidence_by_id[evidence_id].items() if figures_section_html not in ("id", "side", "kind", "numbers", "calc_result")} for evidence_id in sorted(cited) if evidence_id in evidence_by_id}
    figures_section_html = (f'<section id="figures"><h2>{escape_html(translate_ui("nav_figures"))}</h2><p class="lede">{escape_html(translate_ui("figures_lede"))}</p>'
           + "".join(general) + "</section>") if general else ""
    # the heading is the Report's own (neutral) title; the Motion is shown below it, labelled
    heading = re.sub(r"^(?:Debate Report|Poročilo o razpravi): ", "", title)
    motion_line = f'<p class="motion"><span>{escape_html(translate_ui("motion_label"))}</span> {escape_html(motion)}</p>' if motion else ""
    # Methodology gets its own tab; report.md keeps it in place. Everything from its heading on is taken,
    # since the methodology template puts it last (section 8).
    methodology_start = body.find('<h2 id="methodology">')
    body, method = (body[:methodology_start], body[methodology_start:]) if methodology_start >= 0 else (body, "")
    # Tabs in order: (key = URL hash and the id of an element in the panel, label key, panel content).
    # A tab with no content is not shown; a later tab is one more entry here.
    tabs = [(tab_id, label, content) for tab_id, label, content in [
        ("report", "nav_report", f'<article id="report"><h2>{escape_html(translate_ui("nav_report"))}</h2>{body}</article>'),
        ("record", "nav_record", record_charts(evidence_by_id, claims, concessions, cruxes, domain_tiers, evidence_requests=evidence_requests) + figures_section_html),
        ("confrontation", "nav_confrontation", confrontation),
        ("methodology", "nav_method", f'<article class="method">{method}</article>' if method else ""),
    ] if content]
    # each tab's content must keep an element with id=key: the link is the jump-menu target without JavaScript
    nav = "".join(f'<a href="#{tab_id}">{escape_html(translate_ui(label))}</a>'
                  + (f'<a class="jump" href="#figures">{escape_html(translate_ui("nav_figures"))}</a>' if tab_id == "record" and general else "")
                  for tab_id, label, _ in tabs)
    panels = "\n".join(f'<div class="panel" id="panel-{tab_id}">{content}</div>' for tab_id, _, content in tabs)
    interface_data = dict(translate_ui("dlg"), results={tab_id: translate_ui(tab_id) for tab_id in AUDIT}, evdir=EVIDENCE_FOLDER)
    page = f"""<!doctype html><html lang="{UI['lang']}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape_html(heading[:100])}</title><style>{CSS}</style></head><body><main>
<header class="top"><div class="kicker">{escape_html(translate_ui("kicker"))}</div><h1>{escape_html(heading)}</h1>{motion_line}
<div class="notice">{escape_html(translate_ui("notice"))}</div>
<nav class="toc">{nav}</nav></header>
{panels}
</main><div id="tip" role="tooltip"></div><dialog id="evdlg"></dialog>
<script type="application/json" id="evdata">{json.dumps(evidence_data, ensure_ascii=False).replace("</", "<\\/")}</script>
<script type="application/json" id="uidata">{json.dumps(interface_data, ensure_ascii=False).replace("</", "<\\/")}</script>
<script>{JS}</script></body></html>"""
    output_folder.mkdir(exist_ok=True)
    output_path = output_folder / f"report{suffix}.html"
    output_path.write_text(page, encoding="utf-8")
    for problem in problems:
        print(problem)
    print(f"{output_path.name} written: {len(figures)} figures, {len(evidence_data)} Evidence embedded")


if __name__ == "__main__":
    main()
