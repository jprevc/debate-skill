"""Build the Short Report: outputs/report-short.md → outputs/report-short.html.

Usage: uv run --script report_html.py <project-folder> --short [--lang <code>]

Reads outputs/report-short[-<lang>].md (from templates/report-short.md), and from the same debate the
Report (report[-<lang>].md: each Dimension's Settled facts, Open questions and values, shown word for word
under "More on this"), figures[-<lang>].json, the Evidence files, and confrontation[-<lang>].md (only to
know whether the full Report has a Confrontation tab to link to). Writes one self-contained page: fonts,
charts, the Evidence quotes and the script are all inside it, so it opens offline.

Prints problems one per line, like report_html.py:
  SHORT    the short report breaks the template: a missing or unknown section, a card whose heading is not
           a Dimension of the Report, a Dimension with no card, a missing Pro or Con, an unknown figure,
           a bad pin, an Evidence link that is missing, failed the Audit or was never audited
  NUMBER   a sentence states a number that none of the Evidence it cites contains (see report_html.py)
  BALANCE  one Side gets more than twice the words of the other in a card, or more Exchange turns
  FIGURE   a figure the short report shows is malformed (the checks of report_html.py)
Exit code 0 always.
"""
from __future__ import annotations

import contextlib
import html
import json
import os
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import report_html as report_html

ASSETS = Path(__file__).resolve().parent.parent / "assets"
SECTIONS = ("glance", "figures", "strength", "dimensions", "values", "unknowns")
REQUIRED = ("glance", "strength", "dimensions", "values", "unknowns")

# Field labels: the canonical English key, then the words accepted for it in other languages.
LABELS = {
    "Name": ["Name", "Naslov"], "Provisions": ["Provisions", "Členi"], "Group": ["Group", "Skupina"],
    "Scale": ["Scale", "Obseg"], "Changes": ["Changes", "Kaj se spremeni"], "Figure": ["Figure", "Slika"],
    "Key fact": ["Key fact", "Ključno dejstvo"], "Pro": ["Pro", "Za"], "Con": ["Con", "Proti"],
    "Key question": ["Key question", "Ključno vprašanje"], "Pro concedes": ["Pro concedes", "Za priznava"],
    "Con concedes": ["Con concedes", "Proti priznava"], "Exchange": ["Exchange", "Razprava"],
    "Dimension": ["Dimension", "Področje"],
}
LABEL_KEY = {word: canonical for canonical, accepted_words in LABELS.items() for word in accepted_words}
LABEL_PATTERN = "|".join(sorted(map(re.escape, LABEL_KEY), key=len, reverse=True))
# a field runs to the next label, or to a blank line followed by a paragraph that is not a list item
FIELD_RE = re.compile(rf"^\*\*({LABEL_PATTERN})\*\*:[ \t]*(.*?)(?=^\*\*(?:{LABEL_PATTERN})\*\*:|\n[ \t]*\n(?=[ \t]*[^\s*-])|\Z)",
                      re.S | re.M)
SIDE_WORDS = {"pro": "PRO", "za": "PRO", "con": "CON", "proti": "CON"}
TURN_RE = re.compile(r"^\s*[-*] \*\*(Pro|Con|Za|Proti) · ([^*]+?)\*\*:?\s*(.+)$", re.M)
PIN_NUMBER = {"PRO": "1", "CON": "2"}

# Interface strings: values are strings or nested dicts of strings, so one precise type would hide nothing.
INTERFACE_STRINGS: dict[str, dict[str, Any]] = {
    "en": {
        "brand": "Short report", "skip": "Skip to content", "nav": "Sections",
        "notice": "This page maps the evidence and the cruxes of the debate. It does not recommend a decision: "
                  "once the facts are laid out, the choice depends on your values.",
        "hint": "Each card has “More on this”; an E-… label opens the quote from its source.",
        "full_text": "Full text:", "full": "the full report",
        "more": "More on this", "more_sub": "findings, open questions, values, the exchange",
        "open_all": "Open all details", "close_all": "Close all details",
        "concedes": "What each Side concedes", "exchange": "How the debate went", "shortened": "shortened",
        "full_chapter": "The full chapter in the report →", "full_conf": "The full exchange, turn by turn →",
        "status_title": "Status of the {n} open questions",
        "groups": {"unsettled": "unsettled", "settled": "settled (both Sides accept the answer)",
                   "leaning Pro": "leaning Pro", "leaning Con": "leaning Con"},
        "chip": {"settled": "settled", "unsettled": "unsettled", "leaning Pro": "leaning Pro", "leaning Con": "leaning Con"},
        "stronger": {"PRO": "Pro is stronger on …", "CON": "Con is stronger on …"},
        "closer": {"PRO": "Closer to Pro", "CON": "Closer to Con"},
        "sources": "Sources:", "none": "none",
        "scale_aria": "Size",
        "drawer": {"source": "Source", "close": "Close the source", "passed": "passed the Audit",
                   "partial": "passed the Audit in part", "failed": "failed the Audit", "not audited": "not audited",
                   "cherry": "partly cherry-picked", "translation": "Translation",
                   "open": "Open the original document ↗", "file": "The full Evidence file, with its Audit",
                   "note": "The quote is verbatim, in the language of its source. The Source Tier says how reliable "
                           "the source is, not which Side is right."},
        "footer": "Written from the debate record: every fact links to a quote from its source, checked by an "
                  "independent Auditor. How the debate was run:",
        "method": "Methodology",
    },
    "sl": {
        "brand": "Kratko poročilo", "skip": "Preskoči na vsebino", "nav": "Poglavja",
        "notice": "Ta stran prikazuje dokaze in ključna vprašanja razprave. Ne priporoča odločitve: ko so dejstva "
                  "predstavljena, je izbira odvisna od vaših vrednot.",
        "hint": "Pri vsakem področju lahko odprete »Več o tem«; oznaka E-… odpre navedek iz vira.",
        "full_text": "Celotno besedilo:", "full": "celotno poročilo",
        "more": "Več o tem", "more_sub": "ugotovitve, odprta vprašanja, vrednote, potek razprave",
        "open_all": "Odpri vse podrobnosti", "close_all": "Zapri vse podrobnosti",
        "concedes": "Kaj priznava vsaka stran", "exchange": "Kako je potekala razprava", "shortened": "skrajšano",
        "full_chapter": "Celotno poglavje v poročilu →", "full_conf": "Celotna razprava, nastop za nastopom →",
        "status_title": "Stanje {n} odprtih vprašanj",
        "groups": {"unsettled": "nerazrešenih", "settled": "razrešenih (obe strani sprejemata odgovor)",
                   "leaning Pro": "v prid strani Za", "leaning Con": "v prid strani Proti"},
        "chip": {"settled": "razrešeno", "unsettled": "nerazrešeno", "leaning Pro": "v prid Za", "leaning Con": "v prid Proti"},
        "stronger": {"PRO": "Za je močnejša pri …", "CON": "Proti je močnejša pri …"},
        "closer": {"PRO": "Bližje Za", "CON": "Bližje Proti"},
        "sources": "Viri:", "none": "nič",
        "scale_aria": "Obseg",
        "drawer": {"source": "Vir", "close": "Zapri vir", "passed": "prestal preverjanje",
                   "partial": "preverjanje delno prestal", "failed": "ni prestal preverjanja", "not audited": "ni preverjeno",
                   "cherry": "deloma selektivno izbran", "translation": "Prevod",
                   "open": "Odpri izvorni dokument ↗", "file": "Celotna datoteka dokaza (z rezultatom preverjanja)",
                   "note": "Navedek je dobeseden, v jeziku vira. Raven vira pove, kako zanesljiv je vir, ne pa, "
                           "katera stran ima prav."},
        "footer": "Napisano iz gradiva razprave: vsako dejstvo se povezuje na navedek iz vira, ki ga je preveril "
                  "neodvisni revizor. Kako je razprava potekala:",
        "method": "Metodologija",
    },
}
CHIP_CLASS = {"settled": "settled", "unsettled": "open", "leaning Pro": "za", "leaning Con": "proti"}

problems: list[str] = []
page_strings: dict[str, Any] = INTERFACE_STRINGS["en"]  # the strings of the language being built; see INTERFACE_STRINGS

# A figure, as parsed from figures.json; its shape is checked by report_html.check_figure.
Figure = dict[str, Any]


def escape_html(value: object) -> str:
    """Returns the value as text that is safe inside HTML, quotes included."""
    return html.escape(str(value), quote=True)


def slug(text: str) -> str:
    """Returns the text as a lowercase slug of letters and digits joined by hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def words(text: str) -> int:
    """Returns the number of words in the text, not counting Evidence links."""
    return len(re.sub(r"\[(E-[A-Z0-9-]+)\]\([^)]*\)", "", text).split())


# ---------- inline markdown ----------

def format_evidence_link(evidence_id: str) -> str:
    """Returns the HTML link to an Evidence file."""
    return f'<a class="ev" href="{report_html.EVIDENCE_FOLDER}/{evidence_id}.md">{evidence_id}</a>'


def render_inline_markdown(text: str, *, chips: bool = True) -> str:
    """The inline Markdown the Report and the template use: Evidence links, other links, bold, italics."""
    text = html.escape(text.strip(), quote=False)
    text = re.sub(rf"\[({report_html.EVIDENCE_ID_PATTERN})\]\([^)]*\)", lambda match: format_evidence_link(match.group(1)), text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", lambda match: f'<a href="{match.group(2)}">{match.group(1)}</a>', text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<i>\1</i>", text)
    if chips:
        text = re.sub(report_html.STATUS_MARK + r"\.?", lambda match: " " + render_status_chip(report_html.STATUS_WORDS[match.group(1)]), text)
    # an Evidence label carries its own frame: drop the parentheses the Markdown wraps it in
    pill = r'<a class="ev" href="[^"]+">[^<]+</a>'
    return re.sub(r"\(\s*(" + pill + r"(?:\s*[,;]\s*" + pill + r")*)\s*\)", r"\1", text)


def add_non_breaking_spaces(html_text: str) -> str:
    """Keep "≈ 1" and a number with a short unit ("1 mrd", "18 %") on one line; the rest may wrap."""
    html_text = re.sub(r"(?<=[≈~<>\d]) (?=[\d\w%€$£]{1,4}(?:[ ,.;]|$))(?![^<]*>)", "&nbsp;", html_text)
    return re.sub(r"\b([A-Z]{3}|[€$£]) (?=\d)(?![^<]*>)", r"\1&nbsp;", html_text)  # "EUR 80", "€ 5"


def render_status_chip(status: str) -> str:
    """Returns the HTML chip that shows a status."""
    return f'<span class="chip {CHIP_CLASS[status]}">{escape_html(page_strings["chip"][status])}</span>'


def bullet_texts(text: str | None) -> list[str]:
    """Returns the text of each bullet-list item in the text; empty for `None`."""
    return [bullet.strip() for bullet in re.findall(r"^\s*[-*] (.+)$", text or "", re.M)]


def read_fields(body: str) -> dict[str, str]:
    """Returns the labelled fields of a block, keyed by their canonical names."""
    fields_by_name: dict[str, str] = {}
    for label, value in FIELD_RE.findall(body):
        fields_by_name[LABEL_KEY[label]] = value.strip()
    return fields_by_name


# ---------- reading ----------

def read_sections(markdown: str) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """{key: (heading, body)} for each "## Heading <!-- key -->"."""
    sections_by_key: dict[str, tuple[str, str]] = {}
    order: list[str] = []
    for match in re.finditer(r"^## (.+?)\s*<!--\s*(\w+)\s*-->\s*$\n(.*?)(?=^## |\Z)", markdown, re.S | re.M):
        head, key, body = match.group(1).strip(), match.group(2).strip(), match.group(3)
        if key not in SECTIONS:
            problems.append(f"SHORT section '{head}': unknown key <!-- {key} -->; use one of {', '.join(SECTIONS)}")
            continue
        sections_by_key[key] = (head, body)
        order.append(key)
    for required_key in REQUIRED:
        if required_key not in sections_by_key:
            problems.append(f"SHORT: no '## … <!-- {required_key} -->' section")
    return sections_by_key, order


def read_report_dimensions(report: str) -> dict[str, dict[str, list[str]]]:
    """{Dimension: {"Settled": [...], "Open questions": [...], "Value questions": [...]}} from Section 2."""
    section_two = re.search(r"^## 2\..*?\n(.*?)(?=^## 3\.|\Z)", report, re.S | re.M)
    dimensions: dict[str, dict[str, list[str]]] = {}
    for match in re.finditer(r"^### (.+?)\n(.*?)(?=^### |\Z)", section_two.group(1) if section_two else "", re.S | re.M):
        body = match.group(2)
        parts = {report_html.LABEL_WORDS[key]: value for key, value in re.findall(
            rf"^\*\*({report_html.LABEL_RE})\*\*(?: \([^)]*\))?:?(.*?)(?=^\*\*(?:{report_html.LABEL_RE})\*\*|\Z)", body, re.S | re.M)}
        dimensions[match.group(1).strip()] = {block: bullet_texts(parts.get(block)) for block in report_html.BLOCKS}
    return dimensions


def _section_keys_and_card_evidence(markdown: str) -> tuple[list[str], list[list[str]]]:
    found_sections, _ = read_sections(strip_comments(markdown))
    cards = re.findall(r"^### .+?\n(.*?)(?=^### |\Z)", found_sections.get("dimensions", ("", ""))[1], re.S | re.M)
    return list(found_sections), [sorted(set(re.findall(rf"\[({report_html.EVIDENCE_ID_PATTERN})\]", card))) for card in cards]


def check_mirror(original: str, translated: str, name: str) -> None:
    """A translated short report has the original's sections, and per card the same Evidence, in the same order."""
    saved = problems[:]
    (original_keys, original_cards), (translated_keys, translated_cards) = _section_keys_and_card_evidence(original), _section_keys_and_card_evidence(translated)
    del problems[:]
    problems.extend(saved)
    if original_keys != translated_keys:
        problems.append(f"SHORT {name}: sections {translated_keys}, but report-short.md has {original_keys}")
    if len(original_cards) != len(translated_cards):
        problems.append(f"SHORT {name}: {len(translated_cards)} cards, but report-short.md has {len(original_cards)}")
    for card_number, (original_ids, translated_ids) in enumerate(zip(original_cards, translated_cards, strict=False), 1):
        if original_ids != translated_ids:
            problems.append(f"SHORT {name}: card {card_number} cites {', '.join(sorted(set(translated_ids) ^ set(original_ids)))} differently from report-short.md")


def strip_comments(text: str) -> str:
    """Returns the text without HTML comments, keeping the section-key comments."""
    return re.sub(r"<!--(?!\s*\w+\s*-->).*?-->", "", text, flags=re.S)  # keeps the section keys


def parse_number(text: str) -> float:
    """Returns the number written in the report language's format as a float."""
    text = text.strip()
    if page_strings["code"] == "sl":
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    return float(text)


# ---------- figures ----------

def build_figure_spec(figure: Figure) -> dict[str, Any]:
    """What the page script needs to draw a figure, after checking its pins."""
    copied_keys = ("id", "type", "title", "unit", "categories", "series", "x_label", "y_label", "emphasis")
    spec = {key: figure[key] for key in copied_keys if key in figure}
    pins: list[dict[str, Any]] = []
    for pin in figure.get("pins", []):
        side = SIDE_WORDS.get(str(pin.get("side", "")).lower())
        position = pin.get("at")
        if not side:
            problems.append(f"SHORT figure '{figure.get('id')}': pin side '{pin.get('side')}' is not pro or con")
            continue
        if figure.get("type") == "bar" and position not in figure.get("categories", []):
            problems.append(f"SHORT figure '{figure.get('id')}': pin at '{position}' is not one of its categories")
            continue
        if figure.get("type") == "line" and not (isinstance(position, list) and len(position) == 2):
            problems.append(f"SHORT figure '{figure.get('id')}': a line-chart pin is at [x, y]")
            continue
        pins.append({"side": side, "n": PIN_NUMBER[side], "at": position})
    spec["pins"] = pins
    for emphasized_category in figure.get("emphasis", []):
        if emphasized_category not in figure.get("categories", []):
            problems.append(f"SHORT figure '{figure.get('id')}': emphasis '{emphasized_category}' is not one of its categories")
    return spec


def render_figure(figure: Figure, spec: Mapping[str, Any] | None) -> str:
    """Returns the HTML of a figure with its legend and cited sources, marking the pinned notes from the spec."""
    legend = ""
    if figure.get("type") == "bar" and len(figure.get("series", [])) > 1:
        legend = '<span class="legend">' + "".join(
            f'<span><i class="k s{min(index + 1, 3)}"></i>{escape_html(series_entry.get("name", ""))}</span>' for index, series_entry in enumerate(figure["series"])) + "</span>"
    evidence_ids = report_html.figure_evidence_ids(figure)
    sources_html = (f'<p class="fig-src">{escape_html(page_strings["sources"])} ' + " ".join(format_evidence_link(evidence_id) for evidence_id in evidence_ids) + "</p>") if evidence_ids else ""
    captions_html = "".join(f'<p class="chart-cap">{render_inline_markdown(figure[key])}</p>' for key in ("caption", "note") if figure.get(key))
    unit = f' <span class="unit">{escape_html(figure["unit"])}</span>' if figure.get("unit") else ""
    return (f'<figure class="fig-chart"><figcaption><b>{escape_html(figure.get("title", ""))}</b>{unit}{legend}</figcaption>'
            f'<div class="chart" data-fig="{escape_html(figure["id"])}" role="img" aria-label="{escape_html(figure.get("title", ""))}"></div>{captions_html}{sources_html}</figure>')


# ---------- pieces of the page ----------

def render_note(side: str, text: str, pinned: bool) -> str:
    """Returns the HTML note of one side, with its pin number when it is pinned."""
    pin_html = f'<span class="pin" aria-hidden="true">{PIN_NUMBER[side]}</span>' if pinned else ""
    css_class = "za" if side == "PRO" else "proti"
    return f'<div class="note {css_class}">{pin_html}<b>{escape_html(report_html.STRINGS[page_strings["code"]][side])}</b>{render_inline_markdown(text)}</div>'


def pinned_sides(spec: Mapping[str, Any] | None) -> set[str]:
    """Returns the sides that have a pinned note in the spec."""
    return {pin["side"] for pin in (spec or {}).get("pins", [])}


def render_deep_panel(dimension: str, report_dimensions: Mapping[str, Mapping[str, list[str]]], card: Mapping[str, str], language_suffix: str,
               has_confrontation: bool, *, heading: str = "h4") -> str:
    """Returns the HTML for one dimension's expandable deep part: the dimension's blocks, what each side concedes,
    the shortened exchange, and links to the full chapter (and confidence section) of the long report.

    :param dimension: the dimension's name, as in the report; it also forms the link anchors.
    :param report_dimensions: each dimension's blocks, keyed by dimension and then by block name, each a list of bullet texts.
    :param card: the dimension's card fields (``Pro concedes``, ``Con concedes``, ``Exchange``).
    :param language_suffix: the language suffix of the long report's file name, or "" for the default language.
    :param has_confrontation: whether the long report has a confidence section for this dimension to link to.
    :param heading: the tag used for the part's sub-headings.
    :returns: the ``deep-part`` div; a part with no blocks, concessions or exchange holds only the links.
    """
    blocks = report_dimensions.get(dimension, {})
    panel_html = '<div class="deep-part">'
    for key in report_html.BLOCKS:
        items = blocks.get(key, [])
        if items:
            panel_html += f'<{heading}>{escape_html(report_html.translate_ui("label_" + key))}</{heading}><ul>' + "".join(f"<li>{render_inline_markdown(item)}</li>" for item in items) + "</ul>"
    concessions = {side: bullet_texts(card.get(f"{'Pro' if side == 'PRO' else 'Con'} concedes", "")) for side in ("PRO", "CON")}
    if any(concessions.values()):
        panel_html += f'<{heading}>{escape_html(page_strings["concedes"])}</{heading}><div class="args">'
        for side in ("PRO", "CON"):
            items = concessions[side] or [page_strings["none"]]
            panel_html += (f'<div class="arg {"za" if side == "PRO" else "proti"}"><b>{escape_html(report_html.STRINGS[page_strings["code"]][side])}</b><ul>'
                  + "".join(f"<li>{render_inline_markdown(item)}</li>" for item in items) + "</ul></div>")
        panel_html += "</div>"
    turns = TURN_RE.findall(card.get("Exchange", ""))
    if turns:
        panel_html += f'<{heading}>{escape_html(page_strings["exchange"])} <span class="h5note">{escape_html(page_strings["shortened"])}</span></{heading}><div class="chat">'
        for side, stage, text in turns:
            css_class = "za" if SIDE_WORDS[side.lower()] == "PRO" else "proti"
            panel_html += f'<div class="bub {css_class}"><span class="who">{escape_html(side)} · {escape_html(stage.strip())}</span>{render_inline_markdown(text)}</div>'
        panel_html += "</div>"
    links = f'<a href="report{language_suffix}.html#dim-{slug(dimension)}">{escape_html(page_strings["full_chapter"])}</a>'
    if has_confrontation:
        links += f'<a href="report{language_suffix}.html#conf-{slug(dimension)}">{escape_html(page_strings["full_conf"])}</a>'
    return panel_html + f'<p class="deeplinks">{links}</p></div>'


def render_details(inner_html: str, *, sub_label: str | None = None) -> str:
    """Returns the HTML expandable block around the inner HTML, with a sub-label on its summary."""
    sub_label = page_strings["more_sub"] if sub_label is None else sub_label
    return (f'<details class="deep"><summary>{escape_html(page_strings["more"])} <span class="sum-sub">{escape_html(sub_label)}</span></summary>'
            f'<div class="deep-body">{inner_html}</div></details>')


def check_card_balance(where: str, pro: str, con: str) -> None:
    """Records a problem when the Pro and Con texts of a card differ too much in length."""
    pro_words, con_words = words(pro), words(con)
    if min(pro_words, con_words) >= 8 and max(pro_words, con_words) > 2 * min(pro_words, con_words):
        problems.append(f"BALANCE {where}: Pro {pro_words} words, Con {con_words} words")


def render_scale(text: str, full_bar_value: float) -> str:
    """Returns the HTML of one card's scale as labelled bars, with the unit under them and a text alternative.

    :param text: the card's ``Scale`` field: ``label value`` entries joined by "·"; an entry without a
        number is taken as the unit (the last one wins).
    :param full_bar_value: the value that fills a whole bar; a negative value draws an empty bar.
    :returns: the bars' ``mc`` div, or a plain note holding the text when it has no ``label value`` entry.
    """
    entry_texts = [entry_text.strip() for entry_text in text.split("·")]
    entries: list[tuple[str, str, float]] = []
    unit = ""
    for entry_text in entry_texts:
        match = re.match(r"^(.+?)\s+(-?[\d.,]+)$", entry_text)
        if match:
            try:
                entries.append((match.group(1), match.group(2), parse_number(match.group(2))))
                continue
            except ValueError:
                pass
        unit = entry_text
    if not entries:
        return f'<p class="mc-none">{render_inline_markdown(text)}</p>'
    bars = "".join(f'<div class="mc-row{" mf" if index else ""}"><span>{escape_html(label)}</span>'
                   f'<i style="--w:{max(0, value) / full_bar_value * 100:.1f}%"></i><b>{escape_html(raw_value)}</b></div>'
                   for index, (label, raw_value, value) in enumerate(entries))
    aria = f'{page_strings["scale_aria"]}: ' + ", ".join(f"{label} {raw_value}" for label, raw_value, _ in entries) + (f" {unit}" if unit else "")
    return f'<div class="mc" role="img" aria-label="{escape_html(aria)}">{bars}<div class="mc-u">{escape_html(unit)}</div></div>'


def largest_scale_value(cards: Iterable[Mapping[str, str]]) -> float:
    """Returns the largest scale value on the cards, or 1 when there is none."""
    largest = 0.0
    for card in cards:
        for entry_text in card.get("Scale", "").split("·"):
            match = re.match(r"^.+?\s+(-?[\d.,]+)$", entry_text.strip())
            if match:
                with contextlib.suppress(ValueError):
                    largest = max(largest, parse_number(match.group(1)))
    return largest or 1


# ---------- the page ----------

def _resolve_figure(figure_id: str, where: str, *, figures: Mapping[Any, dict[str, Any]], shown: dict[str, dict[str, Any]],
                figure_file_name: str, evidence: Any) -> tuple[Figure, dict[str, Any]] | tuple[None, None]:
    figure = figures.get(figure_id)
    if not figure:
        problems.append(f"SHORT {where}: figure '{figure_id}' is not in {figure_file_name}")
        return None, None
    if figure_id not in shown:
        if not report_html.check_figure(figure, evidence):
            return None, None
        shown[figure_id] = build_figure_spec(figure)
    return figure, shown[figure_id]


def build_short_report(folder: Path, output_folder: Path, lang: str | None, language_code: str) -> tuple[Path, int, int] | None:
    """Write outputs/report-short[-<lang>].html; return (path, figures shown, Evidence embedded) or None."""
    global page_strings
    page_strings = dict(INTERFACE_STRINGS.get(language_code, INTERFACE_STRINGS["en"]), code=language_code)
    language_suffix = f"-{lang}" if lang else ""
    short_path = output_folder / f"report-short{language_suffix}.md"
    if not short_path.exists():
        print(f"{short_path.name} missing in {output_folder}: write it from templates/report-short.md first")
        return None
    short_text = short_path.read_text(encoding="utf-8")
    problems.extend(report_html.numcheck.check_prose(short_text, short_path.name, folder / "evidence"))
    short_markdown = strip_comments(short_text)
    if lang and (output_folder / "report-short.md").exists():
        check_mirror((output_folder / "report-short.md").read_text(encoding="utf-8"), short_markdown, short_path.name)
    report_path = output_folder / f"report{language_suffix}.md"
    report = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    if not report:
        problems.append(f"SHORT: {report_path.name} missing; the 'More on this' panels need it")
    report_dimensions = read_report_dimensions(report)
    has_confrontation = (output_folder / f"confrontation{language_suffix}.md").exists()

    evidence = report_html.load_evidence(folder)
    for evidence_entry in evidence.values():
        if evidence_entry["url"] and not re.match(r"[a-z][a-z0-9+.-]*:", evidence_entry["url"], re.I):
            evidence_entry["url"] = urllib.parse.quote(os.path.relpath(folder / evidence_entry["url"], output_folder))
    figures: dict[str, Figure] = {}
    figures_path = folder / f"figures{language_suffix}.json"
    if not figures_path.exists():
        figures_path = folder / "figures.json"
    if figures_path.exists():
        try:
            figures = {figure.get("id"): figure for figure in json.loads(figures_path.read_text(encoding="utf-8")).get("figures", [])}
        except json.JSONDecodeError as error:
            problems.append(f"FIGURE {figures_path.name}: invalid JSON — {error}")
    shown: dict[str, dict[str, Any]] = {}

    title_match = re.search(r"^# (.+)$", short_markdown, re.M)
    title = title_match.group(1).strip() if title_match else "Short report"
    title = re.sub(r"^(?:Debate Report|Poročilo o razpravi): ", "", title)  # as the full Report's heading
    preamble = short_markdown[title_match.end():] if title_match else short_markdown
    preamble = preamble.split("\n## ", 1)[0]
    paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", preamble) if paragraph.strip()]
    lede = paragraphs[0] if paragraphs else ""
    meta = paragraphs[1] if len(paragraphs) > 1 else ""
    found_sections, order = read_sections(short_markdown)
    attached: list[str] = []  # Dimensions shown in the figures section instead of as cards

    html_by_section: dict[str, str] = {}
    # glance
    if "glance" in found_sections:
        head, body = found_sections["glance"]
        items = []
        for bullet in bullet_texts(body):
            match = re.match(r"^\*\*(.+?)\*\*:\s*(.+?)\s+[—–]\s+(.+)$", bullet)
            if not match:
                problems.append(f"SHORT {head}: '{bullet[:60]}' is not '**label**: figure — text'")
                continue
            items.append(f'<div class="fig"><h3 class="lab">{render_inline_markdown(match.group(1))}</h3>'
                         f'<div class="big">{add_non_breaking_spaces(render_inline_markdown(match.group(2)))}</div><p>{render_inline_markdown(match.group(3))}</p></div>')
        if len(items) != 4:
            problems.append(f"SHORT {head}: {len(items)} items; the template asks for four")
        html_by_section["glance"] = (f'<section id="glance" aria-labelledby="h-glance"><h2 id="h-glance" class="vh">{escape_html(head)}</h2>'
                         f'<div class="figs">{"".join(items)}</div></section>')
    # key figures
    if "figures" in found_sections:
        head, body = found_sections["figures"]
        lead_text = body.split("\n### ", 1)[0]
        section_html = f'<section id="figures"><h2>{escape_html(head)}</h2>' + "".join(
            f'<p class="sub">{render_inline_markdown(paragraph)}</p>' for paragraph in re.split(r"\n\s*\n", lead_text) if paragraph.strip())
        deep_dimensions = []
        for match in re.finditer(r"^### (.+?)\n(.*?)(?=^### |\Z)", body, re.S | re.M):
            figure_id, figure_fields = match.group(1).strip(), read_fields(match.group(2))
            figure, spec = _resolve_figure(figure_id, head, figures=figures, shown=shown, figure_file_name=figures_path.name, evidence=evidence)
            if figure_fields.get("Dimension"):
                deep_dimensions.append(figure_fields["Dimension"])
            if not figure:
                continue
            pins = pinned_sides(spec)
            notes = "".join(render_note(side, figure_fields[label], side in pins) for side, label in (("PRO", "Pro"), ("CON", "Con")) if figure_fields.get(label))
            if figure_fields.get("Pro") and figure_fields.get("Con"):
                check_card_balance(f"{head} / {figure_id}", figure_fields["Pro"], figure_fields["Con"])
            section_html += (f'<div class="story{"" if notes else " single"}">{render_figure(figure, spec)}'
                  + (f'<aside class="pins">{notes}</aside>' if notes else "") + "</div>")
        for dimension in deep_dimensions:
            if dimension not in report_dimensions:
                problems.append(f"SHORT {head}: Dimension '{dimension}' is not a '### ' heading in Section 2 of {report_path.name}")
                continue
            attached.append(dimension)
            section_html += f'<div class="deep-solo" id="d-{slug(dimension)}">' + render_details(render_deep_panel(dimension, report_dimensions, {}, language_suffix, has_confrontation, heading="h3"), sub_label=dimension) + "</div>"
        html_by_section["figures"] = section_html + "</section>"
    # dimension cards (read before the strength section, which links to them)
    cards = []
    if "dimensions" in found_sections:
        head, body = found_sections["dimensions"]
        lead_text = body.split("\n### ", 1)[0]
        for match in re.finditer(r"^### (.+?)\n(.*?)(?=^### |\Z)", body, re.S | re.M):
            cards.append(dict(read_fields(match.group(2)), dim=match.group(1).strip()))
    card_dimensions = [card["dim"] for card in cards]
    for dimension in card_dimensions:
        if report_dimensions and dimension not in report_dimensions:
            problems.append(f"SHORT card '{dimension}': not a '### ' heading in Section 2 of {report_path.name}")
        if card_dimensions.count(dimension) > 1:
            problems.append(f"SHORT card '{dimension}': appears {card_dimensions.count(dimension)} times")
    for dimension in report_dimensions:
        if dimension not in card_dimensions and dimension not in attached:
            problems.append(f"SHORT: Dimension '{dimension}' has no card and is not attached to the figures section")
    card_anchors = {dimension: f"d-{slug(dimension)}" for dimension in card_dimensions + attached}
    # strength + unit chart
    if "strength" in found_sections:
        head, body = found_sections["strength"]
        strength_fields = read_fields(body)
        rest = FIELD_RE.sub("", body)
        lead_paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", rest) if paragraph.strip() and not paragraph.strip().startswith(("-", "*"))]
        questions = []
        for dimension, parts in report_dimensions.items():
            for bullet in parts.get("Open questions", []):
                status_match = re.search(report_html.STATUS_MARK, bullet)
                if status_match:
                    question = re.match(r"^\*\*(.+?)\*\*", bullet)
                    questions.append((report_html.STATUS_WORDS[status_match.group(1)], question.group(1) if question else bullet[:80], dimension))
        question_count = len(questions)
        groups_html = ""
        if question_count:
            unsettled_questions = [question for question in questions if question[0] == "unsettled"]
            groups_html += (f'<div class="ugroup open"><div class="uhead"><b>{len(unsettled_questions)}</b> {escape_html(page_strings["groups"]["unsettled"])}</div>'
                       f'<div class="ucells">' + '<i class="u open"></i>' * len(unsettled_questions) + "</div></div>")
            for status in ("settled", "leaning Pro", "leaning Con"):
                status_questions = [question for question in questions if question[0] == status]
                if not status_questions:
                    continue
                question_items_html = "".join(f'<li><i class="u {CHIP_CLASS[status]}" aria-hidden="true"></i>'
                                + (f'<a href="#{card_anchors[dimension]}">{render_inline_markdown(question, chips=False)}</a>' if dimension in card_anchors else render_inline_markdown(question, chips=False)) + "</li>"
                                for _, question, dimension in status_questions)
                groups_html += (f'<div class="ugroup"><div class="uhead"><b>{len(status_questions)}</b> {escape_html(page_strings["groups"][status])}</div>'
                           f'<ul class="uq">{question_items_html}</ul></div>')
        counts = ", ".join(f'{sum(1 for question in questions if question[0] == status)} {page_strings["groups"][status]}' for status in ("settled", "leaning Pro", "leaning Con", "unsettled"))
        unit_chart_html = (f'<figure class="units" aria-label="{escape_html(page_strings["status_title"].format(n=question_count))}: {escape_html(counts)}">'
                 f'<figcaption><b>{escape_html(page_strings["status_title"].format(n=question_count))}</b></figcaption><div class="urow">{groups_html}</div></figure>') if question_count else ""
        columns_html = ""
        for side, label in (("PRO", "Pro"), ("CON", "Con")):
            if not strength_fields.get(label):
                problems.append(f"SHORT {head}: no **{label}** list")
            columns_html += (f'<div class="col {"za" if side == "PRO" else "proti"}"><h3>{escape_html(page_strings["stronger"][side])}</h3><ul>'
                     + "".join(f"<li>{render_inline_markdown(bullet)}</li>" for bullet in bullet_texts(strength_fields.get(label, ""))) + "</ul></div>")
        lead_html = f'<p class="sub">{render_inline_markdown(lead_paragraphs[0])}</p>' if lead_paragraphs else ""
        fine_print_html = "".join(f'<p class="fine">{render_inline_markdown(paragraph)}</p>' for paragraph in lead_paragraphs[1:])
        html_by_section["strength"] = f'<section id="strength"><h2>{escape_html(head)}</h2>{lead_html}{unit_chart_html}<div class="pair">{columns_html}</div>{fine_print_html}</section>'
    # dimensions
    if "dimensions" in found_sections:
        head, body = found_sections["dimensions"]
        lead_paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", body.split("\n### ", 1)[0]) if paragraph.strip()]
        largest_scale = largest_scale_value(cards)
        section_html = (f'<section id="dimensions"><h2>{escape_html(head)}</h2>' + "".join(f'<p class="sub">{render_inline_markdown(paragraph)}</p>' for paragraph in lead_paragraphs)
             + f'<div class="toolbar"><button type="button" class="openall" id="openAll" aria-pressed="false"'
               f' data-open-label="{escape_html(page_strings["open_all"])}" data-close-label="{escape_html(page_strings["close_all"])}">{escape_html(page_strings["open_all"])}</button></div>')
        group = None
        for card in cards:
            dimension = card["dim"]
            for label in ("Changes", "Pro", "Con"):
                if not card.get(label):
                    problems.append(f"SHORT card '{dimension}': no **{label}**")
            if card.get("Pro") and card.get("Con"):
                check_card_balance(f"card '{dimension}'", card["Pro"], card["Con"])
            sides = [SIDE_WORDS[turn[0].lower()] for turn in TURN_RE.findall(card.get("Exchange", ""))]
            if sides and abs(sides.count("PRO") - sides.count("CON")) > 1:
                problems.append(f"BALANCE card '{dimension}': Exchange has {sides.count('PRO')} Pro and {sides.count('CON')} Con turns")
            malformed_lines = [line for line in bullet_texts(card.get("Exchange", "")) if not TURN_RE.match("- " + line)]
            for line in malformed_lines:
                problems.append(f"SHORT card '{dimension}': Exchange line '{line[:50]}' is not '- **<Side> · <Stage>**: text'")
            if card.get("Group") and card["Group"] != group:
                group = card["Group"]
                section_html += f'<div class="group-h"><h3>{render_inline_markdown(group)}</h3></div>'
            spec, figure_html = None, ""
            if card.get("Figure"):
                figure, spec = _resolve_figure(card["Figure"], f"card '{dimension}'", figures=figures, shown=shown, figure_file_name=figures_path.name, evidence=evidence)
                if figure:
                    figure_html = render_figure(figure, spec)
            pins = pinned_sides(spec)
            card_name = card.get("Name") or dimension
            provisions_html = f'<span class="art">{render_inline_markdown(card["Provisions"])}</span>' if card.get("Provisions") else ""
            meta_column_html = f'<h3>{render_inline_markdown(card_name)}{provisions_html}</h3>' + (render_scale(card["Scale"], largest_scale) if card.get("Scale") else "")
            card_main_html = f'<p class="what">{render_inline_markdown(card.get("Changes", ""))}</p>' + figure_html
            if card.get("Key fact"):
                card_main_html += f'<p class="fact">{render_inline_markdown(card["Key fact"])}</p>'
            if card.get("Key question"):
                key_question = card["Key question"]
                match = re.match(r"^(.*?)\s*" + report_html.STATUS_MARK + r"\s*[—–-]?\s*(.*)$", key_question, re.S)
                if match:
                    card_main_html += (f'<div class="q"><div><span class="qq">{render_inline_markdown(match.group(1))}</span>{render_status_chip(report_html.STATUS_WORDS[match.group(2)])}</div>'
                             + (f'<p class="qa">{render_inline_markdown(match.group(3))}</p>' if match.group(3).strip() else "") + "</div>")
                else:
                    problems.append(f"SHORT card '{dimension}': Key question has no '· Status: …' marker")
                    card_main_html += f'<div class="q"><div><span class="qq">{render_inline_markdown(key_question)}</span></div></div>'
            notes = "".join(render_note(side, card[label], side in pins) for side, label in (("PRO", "Pro"), ("CON", "Con")) if card.get(label))
            section_html += (f'<article class="m" id="d-{slug(dimension)}"><div class="m-meta">{meta_column_html}</div><div class="m-main">{card_main_html}</div>'
                  f'<div class="m-notes">{notes}</div>{render_details(render_deep_panel(dimension, report_dimensions, card, language_suffix, has_confrontation))}</article>')
        html_by_section["dimensions"] = section_html + "</section>"
    # values
    if "values" in found_sections:
        head, body = found_sections["values"]
        table_lines = [line for line in re.findall(r"^\|(.+)\|\s*$", body, re.M)]
        cells = [[cell.strip() for cell in row.split("|")] for row in table_lines]
        cells = [row for row in cells if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in row)]
        lead_paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", body) if paragraph.strip() and not paragraph.strip().startswith("|")]
        if not cells or any(len(row) != 3 for row in cells):
            problems.append(f"SHORT {head}: the table needs three columns: Pro | area | Con")
            cells = [row for row in cells if len(row) == 3]
        table_head, table_body = (cells[0], cells[1:]) if cells else (["", "", ""], [])
        table_rows_html = "".join(f'<tr><td class="za">{render_inline_markdown(pro_cell)}</td><th class="topic" scope="row">{render_inline_markdown(area_cell)}</th><td class="proti">{render_inline_markdown(con_cell)}</td></tr>'
                      for pro_cell, area_cell, con_cell in table_body)
        html_by_section["values"] = (f'<section id="values"><h2>{escape_html(head)}</h2>' + "".join(f'<p class="sub">{render_inline_markdown(paragraph)}</p>' for paragraph in lead_paragraphs)
                         + f'<table class="values"><thead><tr><th class="za" scope="col">{render_inline_markdown(table_head[0])}</th>'
                           f'<th class="topic" scope="col">{render_inline_markdown(table_head[1])}</th><th class="proti" scope="col">{render_inline_markdown(table_head[2])}</th></tr></thead>'
                           f'<tbody>{table_rows_html}</tbody></table></section>')
    # unknowns
    if "unknowns" in found_sections:
        head, body = found_sections["unknowns"]
        items = re.findall(r"^\s*\d+\.\s+(.+)$", body, re.M)
        lead_paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", body) if paragraph.strip() and not re.match(r"\d+\.", paragraph.strip())]
        list_items_html = ""
        for item in items:
            match = re.match(r"^\*\*(.+?)\*\*:?\s*(.*)$", item)
            list_items_html += (f"<li><b>{render_inline_markdown(match.group(1))}</b><span>{render_inline_markdown(match.group(2))}</span></li>" if match else f"<li><span>{render_inline_markdown(item)}</span></li>")
        html_by_section["unknowns"] = (f'<section id="unknowns"><h2>{escape_html(head)}</h2>' + "".join(f'<p class="sub">{render_inline_markdown(paragraph)}</p>' for paragraph in lead_paragraphs)
                           + f'<ol class="unknown">{list_items_html}</ol></section>')

    main_html = "\n".join(html_by_section[section_key] for section_key in order if section_key in html_by_section)
    navigation_html = "".join(f'<a href="#{section_key}">{escape_html(found_sections[section_key][0])}</a>' for section_key in order if section_key in html_by_section)
    brand = title.split(":", 1)[0] if ":" in title and len(title.split(":", 1)[0]) <= 30 else page_strings["brand"]
    brand_suffix_html = f' <span>{escape_html(page_strings["brand"].lower())}</span>' if brand != page_strings["brand"] else ""
    first = next((section_key for section_key in order if section_key in html_by_section), "glance")

    # Evidence the page cites: checked, then embedded for the source panel
    cited_ids = sorted(set(re.findall(rf"evidence/({report_html.EVIDENCE_ID_PATTERN})\.md", main_html)))
    for evidence_id in cited_ids:
        if evidence_id not in evidence:
            problems.append(f"SHORT: {evidence_id} is cited but has no Evidence file")
        elif evidence[evidence_id]["audit"] == "failed":
            problems.append(f"SHORT: {evidence_id} failed the Audit; take it out")
        elif evidence[evidence_id]["audit"] == "not audited":
            problems.append(f"SHORT: {evidence_id} was never audited")
    cited_evidence: dict[str, dict[str, Any]] = {}
    for evidence_id in cited_ids:
        if evidence_id in evidence:
            entry = evidence[evidence_id]
            quote_text = entry["quote"] if len(entry["quote"]) <= 1500 else entry["quote"][:1500].rsplit(" ", 1)[0] + " …"
            cited_evidence[evidence_id] = {"title": entry["title"], "publisher": entry["publisher"], "published": entry["published"], "url": entry["url"],
                       "quote": quote_text, "translation": entry["translation"][:1500], "tier": entry["tier"], "audit": entry["audit"],
                       "cherry": entry["cherry"]}
    script_strings = dict(page_strings["drawer"], closer_pro=page_strings["closer"]["PRO"], closer_con=page_strings["closer"]["CON"], tiers=report_html.STRINGS[language_code]["tier_names"], dec="," if language_code == "sl" else ".",
              thou="." if language_code == "sl" else ",", evdir=report_html.EVIDENCE_FOLDER)
    dump_json = lambda value: json.dumps(value, ensure_ascii=False).replace("</", "<\\/")  # noqa: E731
    css = (ASSETS / "fonts.css").read_text(encoding="utf-8") + CSS
    page = f"""<!doctype html>
<html lang="{escape_html(language_code)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape_html(title[:100])}</title>
<style>{css}</style>
</head>
<body>
<a class="skip" href="#{first}">{escape_html(page_strings["skip"])}</a>
<nav class="toc" aria-label="{escape_html(page_strings["nav"])}"><div class="toc-in">
<a class="brand" href="#top">{escape_html(brand)}{brand_suffix_html}</a>
<div class="toc-links">{navigation_html}</div>
</div></nav>
<header class="top" id="top">
<h1>{render_inline_markdown(title, chips=False)}</h1>
<p class="lede">{render_inline_markdown(lede)}</p>
<div class="meta">{render_inline_markdown(meta)} · {escape_html(page_strings["full_text"])} <a href="report{language_suffix}.html">{escape_html(page_strings["full"])}</a><span class="hint">{escape_html(page_strings["hint"])}</span></div>
<p class="notice">{escape_html(page_strings["notice"])}</p>
</header>
<main>
{main_html}
</main>
<footer><p>{escape_html(page_strings["footer"])} <a href="report{language_suffix}.html#methodology">{escape_html(page_strings["method"])}</a>.</p></footer>
<dialog class="drawer" id="evd" aria-labelledby="evdTitle"><div class="dr-in" id="evdIn"></div></dialog>
<script type="application/json" id="evdata">{dump_json(cited_evidence)}</script>
<script type="application/json" id="figdata">{dump_json(shown)}</script>
<script type="application/json" id="uidata">{dump_json(script_strings)}</script>
<script>{JS}</script>
</body>
</html>
"""
    output_path = output_folder / f"report-short{language_suffix}.html"
    output_path.write_text(page, encoding="utf-8")
    return output_path, len(shown), len(cited_evidence)


def main(args: list[str]) -> None:
    """Writes the short report for one debate and prints the problems found and a one-line summary.

    :param args: the debate folder, then optionally ``--lang <code>`` anywhere; the option is removed from the list.
    :raises IndexError: when no folder is given, or ``--lang`` has no value.
    """
    lang = None
    if "--lang" in args:
        lang_index = args.index("--lang")
        lang = args[lang_index + 1].lower()
        del args[lang_index:lang_index + 2]
    folder, output_folder = report_html.layout(Path(args[0]))
    report_html.EVIDENCE_FOLDER = urllib.parse.quote(os.path.relpath(folder / "evidence", output_folder))
    _, _, report_lang = report_html.read_motion(folder, lang=lang)
    language_code = lang or report_html.LANG_NAMES.get(report_lang.lower(), "en" if not report_lang else None)
    if language_code not in INTERFACE_STRINGS:
        problems.append(f"LANG {lang or report_lang}: no interface strings for the short report; using English")
        language_code = "en"
    report_html.UI = report_html.STRINGS.get(language_code, report_html.STRINGS["en"])
    result = build_short_report(folder, output_folder, lang, language_code)
    for problem in report_html.problems + problems:
        print(problem)
    if result:
        output_path, figure_count, evidence_count = result
        print(f"{output_path.name} written: {figure_count} figures, {evidence_count} Evidence embedded")


CSS = r"""
:root{
  --bg:#fbfbfa;--paper:#fff;--ink:#1c1c1e;--ink-2:#45454a;--ink-3:#66666b;--line:#dcd9d2;--line-2:#ecebe7;
  --data:#c9c6bf;--data-mid:#8f8b84;--data-strong:#1c1c1e;--on-data:#fff;
  --za:#0f6b78;--proti:#7b3f8c;
  --sans:"Schibsted Grotesk",ui-sans-serif,system-ui,"Segoe UI",Roboto,Arial,sans-serif;
  --serif:"Literata",Georgia,"Times New Roman",serif;
  --col:680px;--page:1180px;--gut:clamp(16px,4vw,48px);color-scheme:light;
}
@media (prefers-color-scheme:dark){:root{
  --bg:#141416;--paper:#1b1b1e;--ink:#ecebe8;--ink-2:#c4c3c0;--ink-3:#9c9ca1;--line:#34343a;--line-2:#26262a;
  --data:#55555c;--data-mid:#86868d;--data-strong:#ecebe8;--on-data:#141416;--za:#62c3cf;--proti:#cc9be3;color-scheme:dark;
}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;scroll-behavior:smooth;scroll-padding-top:64px}
@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.65 var(--serif);font-variant-numeric:lining-nums;-webkit-font-smoothing:antialiased}
:focus-visible{outline:2px solid var(--ink);outline-offset:3px;border-radius:2px}
a{color:inherit;text-decoration-color:var(--ink-3);text-underline-offset:.2em;text-decoration-thickness:1px}
a:hover{text-decoration-color:var(--ink);text-decoration-thickness:2px}
h1,h2,h3,h4{font-family:var(--sans);text-wrap:balance;margin:0}
p,li{text-wrap:pretty}
b,strong{font-weight:650}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.skip{position:absolute;left:-999px;top:8px;background:var(--ink);color:var(--bg);padding:8px 12px;font:600 14px var(--sans);z-index:20}
.skip:focus{left:8px}
nav.toc{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--bg) 94%,transparent);backdrop-filter:saturate(1.2) blur(8px);border-bottom:1px solid var(--line)}
.toc-in{max-width:var(--page);margin:0 auto;padding:0 var(--gut);display:flex;align-items:center;gap:28px;height:52px}
.brand{font:800 15px var(--sans);text-decoration:none;white-space:nowrap;letter-spacing:-.01em}
.brand span{font-weight:400;color:var(--ink-3)}
.toc-links{display:flex;gap:22px;overflow-x:auto;scrollbar-width:none;height:100%;align-items:stretch}
.toc-links::-webkit-scrollbar{display:none}
.toc-links a{display:flex;align-items:center;font:500 14px var(--sans);color:var(--ink-3);text-decoration:none;white-space:nowrap;border-bottom:2px solid transparent;margin-bottom:-1px}
.toc-links a:hover{color:var(--ink)}
.toc-links a[aria-current="true"]{color:var(--ink);border-bottom-color:var(--ink)}
@media (max-width:760px){.brand span{display:none}.toc-in{gap:16px}.toc-links{-webkit-mask-image:linear-gradient(90deg,#000 85%,transparent);mask-image:linear-gradient(90deg,#000 85%,transparent);padding-right:24px}}
header.top,main>section,footer{max-width:var(--page);margin:0 auto;padding-left:var(--gut);padding-right:var(--gut)}
header.top{padding-top:clamp(28px,4.5vw,56px)}
h1{font-weight:800;font-size:clamp(32px,4.8vw,58px);line-height:1.04;letter-spacing:-.028em;max-width:24ch}
.lede{font-size:clamp(18px,1.8vw,21px);line-height:1.5;color:var(--ink-2);max-width:var(--col);margin:20px 0 0}
.meta{font:400 14px/1.6 var(--sans);color:var(--ink-3);margin-top:20px;max-width:var(--col)}
.meta .hint{display:block}
.notice{font:400 15.5px/1.55 var(--serif);color:var(--ink-2);max-width:var(--col);margin:14px 0 0;padding-top:14px;border-top:1px solid var(--line)}
main>section{padding-top:clamp(56px,8vw,104px)}
main>section#glance{padding-top:clamp(36px,5vw,56px)}
h2{font-weight:800;font-size:clamp(26px,3vw,36px);line-height:1.1;letter-spacing:-.02em;max-width:24ch}
.sub{color:var(--ink-2);max-width:var(--col);margin:12px 0 0}
.figs{display:grid;grid-template-columns:repeat(4,1fr);border-top:2px solid var(--ink)}
.fig{display:flex;flex-direction:column;padding:18px 22px 4px 0}
.fig+.fig{padding-left:22px;border-left:1px solid var(--line)}
.fig .big{order:-1;font:800 clamp(24px,2.5vw,32px)/1.08 var(--sans);letter-spacing:-.025em;margin-bottom:10px}
.fig .lab{font:700 15px/1.3 var(--sans);margin:0 0 6px}
.fig p{font-size:15.5px;line-height:1.55;color:var(--ink-2);margin:0 0 8px}
@media (max-width:980px){.figs{grid-template-columns:1fr 1fr}.fig:nth-child(3){padding-left:0;border-left:0}.fig:nth-child(n+3){border-top:1px solid var(--line);margin-top:8px}}
@media (max-width:560px){.figs{grid-template-columns:1fr}.fig,.fig+.fig{padding:16px 0 6px;border-left:0}.fig+.fig{border-top:1px solid var(--line)}}
.chip{display:inline-flex;align-items:center;gap:6px;font:600 13px/1.3 var(--sans);white-space:nowrap;color:var(--ink-2);vertical-align:1px}
.chip::before{content:"";width:10px;height:10px;flex:none}
.chip.settled::before{border-radius:50%;background:var(--ink)}
.chip.za{color:var(--za)}.chip.za::before{background:var(--za)}
.chip.proti{color:var(--proti)}.chip.proti::before{background:var(--proti);clip-path:polygon(50% 0,100% 100%,0 100%);width:11px;height:11px}
.chip.open::before{border-radius:50%;box-shadow:inset 0 0 0 1.5px var(--ink-3)}
figure{margin:0}
.units{margin-top:32px}
.units figcaption,.fig-chart figcaption{font:700 16px var(--sans);display:flex;flex-wrap:wrap;gap:6px 18px;align-items:baseline}
.fig-chart figcaption .unit{font-weight:400;font-size:14px;color:var(--ink-3)}
.urow{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr));gap:22px 36px;margin-top:16px}
.ugroup.open{grid-column:1/-1}
.uq{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:10px}
.uq li{display:grid;grid-template-columns:22px 1fr;gap:10px;align-items:start;font:500 15px/1.4 var(--sans)}
.uq a{text-decoration:none}.uq a:hover{text-decoration:underline}
.ugroup .uhead{font:400 14px var(--sans);color:var(--ink-2);margin-bottom:8px}
.ugroup .uhead b{font-size:22px;font-weight:800;color:var(--ink);margin-right:4px;letter-spacing:-.02em}
.ucells{display:flex;flex-wrap:wrap;gap:5px}
.u{display:block;width:22px;height:22px}
.u.settled{background:var(--ink);border-radius:50%}
.u.za{background:var(--za)}
.u.proti{background:var(--proti);clip-path:polygon(50% 0,100% 100%,0 100%)}
.u.open{border-radius:50%;box-shadow:inset 0 0 0 1.5px var(--ink-3)}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:0 48px;margin-top:40px}
.pair .col{border-top:3px solid}
.pair .col.za{border-color:var(--za)}.pair .col.proti{border-color:var(--proti)}
.pair h3{font:700 18px var(--sans);padding:12px 0 6px}
.pair .za h3{color:var(--za)}.pair .proti h3{color:var(--proti)}
.pair ul{list-style:none;margin:0;padding:0}
.pair li{font-size:16px;line-height:1.55;padding:12px 0;border-bottom:1px solid var(--line-2)}
.pair li b{font-family:var(--sans);font-weight:700;font-size:15.5px}
@media (max-width:760px){.pair{grid-template-columns:1fr;gap:28px}}
.fine{font:400 15px/1.55 var(--sans);color:var(--ink-3);max-width:var(--col);margin:18px 0 0}
.chart{width:100%;margin-top:10px}
.chart svg{display:block;width:100%;height:auto;overflow:visible}
.chart text{fill:var(--ink-2);font:400 13px var(--sans)}
.chart .val{fill:var(--ink);font-weight:700}
.chart .lbl{fill:var(--ink)}
.chart-cap{font:400 14px/1.55 var(--sans);color:var(--ink-3);margin:10px 0 0;max-width:var(--col)}
.fig-src{font:400 13px/1.6 var(--sans);color:var(--ink-3);margin:6px 0 0}
.legend{display:inline-flex;flex-wrap:wrap;gap:4px 16px;font:400 13.5px var(--sans);color:var(--ink-2)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.k{display:inline-block;width:12px;height:12px}
.k.s1{background:var(--data-strong)}.k.s2{background:var(--data)}.k.s3{background:var(--data-mid)}
.story{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:40px;margin-top:40px;align-items:start}
.story.single{grid-template-columns:minmax(0,760px)}
.pins{padding-top:30px;display:flex;flex-direction:column;gap:22px}
@media (max-width:900px){.story{grid-template-columns:1fr;gap:18px}.pins{padding-top:0}}
.note{position:relative;font-size:15.5px;line-height:1.55;padding:10px 0 0;border-top:3px solid}
.note>b:first-of-type{display:block;font:700 13px var(--sans);letter-spacing:.06em;text-transform:uppercase;margin-bottom:4px}
.note.za{border-color:var(--za)}.note.za>b:first-of-type{color:var(--za)}
.note.proti{border-color:var(--proti)}.note.proti>b:first-of-type{color:var(--proti)}
.pin{float:right;display:inline-grid;place-items:center;width:22px;height:22px;border-radius:50%;font:700 12px var(--sans);color:var(--on-data);margin:-1px 0 4px 8px}
.note.za .pin{background:var(--za)}.note.proti .pin{background:var(--proti)}
.group-h{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 14px;margin:64px 0 0;padding-bottom:10px;border-bottom:2px solid var(--ink)}
.group-h h3{font:800 22px var(--sans);letter-spacing:-.015em}
.toolbar{margin-top:20px}
.openall{font:600 14px var(--sans);color:var(--ink);background:none;border:1px solid var(--line);padding:8px 14px;cursor:pointer;min-height:40px}
.openall:hover{border-color:var(--ink)}
article.m{display:grid;grid-template-columns:200px minmax(0,1fr) 280px;gap:0 40px;padding:32px 0 28px;border-bottom:1px solid var(--line)}
.m-meta h3{font:800 20px/1.2 var(--sans);letter-spacing:-.015em}
.m-meta .art{display:block;font:400 13.5px var(--sans);color:var(--ink-3);margin-top:4px;letter-spacing:0}
.mc{margin-top:14px}
.mc-row{display:grid;grid-template-columns:minmax(24px,auto) 1fr auto;align-items:center;gap:8px;font:600 12px var(--sans);color:var(--ink-3);height:20px}
.mc-row i{display:block;height:9px;width:var(--w);background:var(--data-strong);min-width:2px}
.mc-row.mf i{background:var(--data)}
.mc-row b{font:700 13px var(--sans);color:var(--ink);font-variant-numeric:tabular-nums}
.mc-u{font:400 12px/1.4 var(--sans);color:var(--ink-3);margin-top:4px}
.mc-none{font:400 13px/1.4 var(--sans);color:var(--ink-3);margin:12px 0 0}
.m-main>*{margin:0}
.m-main>*+*{margin-top:16px}
.what{font-size:17px}
.fact{font-size:16px;color:var(--ink-2);padding-left:14px;border-left:1px solid var(--ink)}
.m-notes{display:flex;flex-direction:column;gap:22px}
.q{font-family:var(--sans);padding-top:14px;border-top:1px solid var(--line-2)}
.q>div{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:baseline}
.q .qq{font:700 16px/1.4 var(--sans)}
.q .qa{font:400 15px/1.55 var(--serif);color:var(--ink-2);margin:6px 0 0}
@media (max-width:1060px){
  article.m{grid-template-columns:180px minmax(0,1fr);gap:0 32px}
  .m-notes{grid-column:2;flex-direction:row;gap:24px;margin-top:22px}.m-notes .note{flex:1}
}
@media (max-width:700px){
  article.m{grid-template-columns:1fr}
  .m-meta{display:grid;grid-template-columns:1fr 132px;gap:0 16px;align-items:start;margin-bottom:16px}
  .mc,.mc-none{margin-top:2px}
  .m-notes{grid-column:1;flex-direction:column;gap:18px}
}
details.deep{grid-column:2/-1;margin-top:22px;border-top:1px solid var(--line-2)}
.deep-solo details.deep{margin-top:40px;border-top:1px solid var(--line)}
details.deep>summary{cursor:pointer;list-style:none;display:flex;flex-wrap:wrap;white-space:nowrap;align-items:center;gap:2px 10px;padding:12px 0;font:700 15px var(--sans);color:var(--ink)}
details.deep>summary::-webkit-details-marker{display:none}
details.deep>summary::before{content:"";width:8px;height:8px;border-right:2px solid currentColor;border-bottom:2px solid currentColor;transform:translateY(-2px) rotate(45deg);transition:transform .2s cubic-bezier(.16,1,.3,1);flex:none}
details.deep[open]>summary::before{transform:translateY(2px) rotate(-135deg)}
details.deep>summary .sum-sub{font-weight:400;color:var(--ink-3);white-space:normal}
details.deep>summary:hover{text-decoration:underline;text-underline-offset:.25em}
details.deep[open]>.deep-body{animation:deepIn .3s cubic-bezier(.16,1,.3,1)}
@keyframes deepIn{from{opacity:0;transform:translateY(-6px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){details.deep[open]>.deep-body{animation:none}details.deep>summary::before{transition:none}}
.deep-body{max-width:860px;padding-bottom:8px}
.deep-body h4,.deep-body h3{font:700 13px var(--sans);letter-spacing:.05em;text-transform:uppercase;color:var(--ink-3);margin:22px 0 8px}
.deep-body .h5note{text-transform:none;letter-spacing:0;font-weight:400}
.deep-body ul{margin:0;padding-left:18px}
.deep-body li{font-size:15.5px;line-height:1.6;margin:0 0 8px;color:var(--ink-2)}
.deep-body li::marker{color:var(--ink-3)}
.deep-body .args{display:grid;grid-template-columns:1fr 1fr;gap:28px}
.deep-body .arg{border-top:3px solid;padding-top:8px}
.deep-body .arg.za{border-color:var(--za)}.deep-body .arg.proti{border-color:var(--proti)}
.deep-body .arg>b{display:block;font:700 13px var(--sans);letter-spacing:.05em;text-transform:uppercase;margin-bottom:6px}
.deep-body .arg.za>b{color:var(--za)}.deep-body .arg.proti>b{color:var(--proti)}
.deep-body .arg li{color:var(--ink);font-size:15px}
.chat{display:grid;grid-template-columns:1fr 1fr;gap:12px 28px}
.bub{font-size:15px;line-height:1.55;padding-top:8px;border-top:1px solid}
.bub .who{display:block;font:700 12px var(--sans);letter-spacing:.05em;text-transform:uppercase;margin-bottom:3px}
.bub.za{grid-column:1;border-color:var(--za)}.bub.za .who{color:var(--za)}
.bub.proti{grid-column:2;border-color:var(--proti)}.bub.proti .who{color:var(--proti)}
.deeplinks{display:flex;flex-wrap:wrap;gap:8px 24px;margin:20px 0 0;font:600 14.5px var(--sans)}
@media (max-width:1060px) and (min-width:701px){details.deep{grid-column:2}}
@media (max-width:700px){details.deep{grid-column:1}details.deep>summary .sum-sub{flex-basis:100%;padding-left:18px;font-size:14px}
  .deep-body .args{grid-template-columns:1fr;gap:18px}.chat{grid-template-columns:1fr}.bub.za,.bub.proti{grid-column:1}.bub.proti{margin-left:24px}}
table.values{width:100%;border-collapse:collapse;margin-top:28px;font-size:16px;line-height:1.5}
table.values thead th{font:700 13px/1.35 var(--sans);letter-spacing:.02em;padding:0 0 10px;vertical-align:bottom;border-bottom:2px solid var(--ink)}
table.values th.za,table.values td.za{text-align:right;width:40%}
table.values th.proti,table.values td.proti{text-align:left;width:40%}
table.values thead th.za{color:var(--za)}table.values thead th.proti{color:var(--proti)}
table.values thead th.topic{text-align:center;color:var(--ink-3)}
table.values tbody th.topic{font:700 14.5px/1.3 var(--sans);text-align:center;padding:14px 18px}
table.values td{padding:14px 0;vertical-align:middle;color:var(--ink-2)}
table.values tbody tr{border-bottom:1px solid var(--line-2)}
table.values td.za{border-right:1px solid var(--za);padding-right:18px}
table.values td.proti{border-left:1px solid var(--proti);padding-left:18px}
@media (max-width:700px){
  table.values thead{display:none}
  table.values,table.values tbody,table.values tr,table.values td,table.values th{display:block;width:100%}
  table.values tbody tr{display:grid;grid-template-columns:1fr 1fr;padding:14px 0}
  table.values tbody th.topic{grid-column:1/-1;text-align:left;padding:0 0 8px}
  table.values td.za,table.values td.proti{text-align:left;padding:2px 12px 0;border:0;font-size:15px}
  table.values td.za{border-left:1px solid var(--za)}
  table.values td.proti{border-left:1px solid var(--proti)}
  table.values td::before{content:attr(data-closer);display:block;font:700 12px var(--sans);letter-spacing:.04em}
  table.values td.za::before{color:var(--za)}table.values td.proti::before{color:var(--proti)}
}
ol.unknown{list-style:none;counter-reset:u;margin:28px 0 0;padding:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:0 48px}
ol.unknown li{counter-increment:u;display:grid;grid-template-columns:44px 1fr;padding:16px 0;border-top:1px solid var(--line)}
ol.unknown li::before{content:counter(u);font:800 26px/1 var(--sans);color:var(--ink-3);grid-row:1/3}
ol.unknown li b{font:700 17px/1.35 var(--sans)}
ol.unknown li span{font-size:15.5px;color:var(--ink-2);margin-top:4px}
.ev{font:500 11.5px var(--sans);color:var(--ink-3);text-decoration:none;white-space:nowrap;border-bottom:1px solid var(--line);padding-bottom:1px;letter-spacing:.01em}
.ev:hover,.ev[aria-expanded="true"]{color:var(--ink);border-color:var(--ink)}
.drawer{position:fixed;z-index:30;inset:0 0 0 auto;width:min(440px,100vw);margin:0;max-height:none;height:100%;border:0;border-left:1px solid var(--line);padding:0;background:var(--paper);color:var(--ink);box-shadow:-24px 0 48px -24px rgba(0,0,0,.25);overflow:auto;animation:drawIn .28s cubic-bezier(.16,1,.3,1)}
@keyframes drawIn{from{transform:translateX(24px);opacity:0}to{transform:none;opacity:1}}
@keyframes sheetIn{from{transform:translateY(24px);opacity:0}to{transform:none;opacity:1}}
@media (max-width:700px){.drawer{inset:auto 0 0 0;width:100vw;height:auto;max-height:78vh;border-left:0;border-top:1px solid var(--line);box-shadow:0 -24px 48px -24px rgba(0,0,0,.3);animation-name:sheetIn}}
@media (prefers-reduced-motion:reduce){.drawer{animation:none}}
.dr-in{padding:20px 24px 28px;font-family:var(--sans)}
.dr-top{display:flex;justify-content:space-between;align-items:center;gap:12px;padding-bottom:12px;border-bottom:2px solid var(--ink)}
.dr-id{font:700 13px var(--sans);letter-spacing:.04em;color:var(--ink-3)}
.dr-x{background:none;border:0;color:var(--ink-2);cursor:pointer;padding:8px;margin:-8px;display:inline-flex}
.dr-x:hover{color:var(--ink)}.dr-x svg{width:18px;height:18px}
.drawer h3{font:800 19px/1.3 var(--sans);margin:16px 0 6px}
.drawer .src{font-size:14px;color:var(--ink-2);margin:0 0 12px}
.drawer .tags{display:flex;flex-wrap:wrap;gap:6px 14px;margin:0 0 14px;font:600 13px var(--sans)}
.drawer .tag.ok{color:var(--za)}.drawer .tag.part{color:var(--proti)}
.drawer .tag::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:currentColor;margin-right:6px;vertical-align:1px}
.drawer blockquote{margin:0;padding:0 0 0 14px;border-left:1px solid var(--ink);font:400 15px/1.6 var(--serif);white-space:pre-wrap;color:var(--ink)}
.drawer .tr{font-size:13px;color:var(--ink-3);margin:14px 0 4px;font-weight:600}
.drawer .links{display:flex;flex-direction:column;gap:8px;margin-top:18px;font-size:14.5px;font-weight:600}
.drawer .note2{font-size:13px;color:var(--ink-3);margin-top:16px;line-height:1.5}
footer{margin-top:96px;padding-top:28px;padding-bottom:64px;border-top:2px solid var(--ink);font:400 15px/1.6 var(--sans);color:var(--ink-2)}
footer p{max-width:var(--col)}
@media print{nav.toc,.openall,.skip,.drawer{display:none!important}body{background:#fff;font-size:11pt}article.m,.fig,.story{break-inside:avoid}main>section{padding-top:24px}}
"""

JS = r"""
(function(){
  function J(id){try{return JSON.parse(document.getElementById(id).textContent);}catch(e){return {};}}
  var EV=J('evdata'), FIG=J('figdata'), UI=J('uidata');
  function escape_html(t){return String(t==null?'':t).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}

  // the section in view, underlined in the sticky menu
  (function(){
    var links=[].slice.call(document.querySelectorAll('.toc-links a')); if(!('IntersectionObserver' in window)) return;
    var map={}; links.forEach(function(a){map[a.getAttribute('href').slice(1)]=a;});
    var io=new IntersectionObserver(function(es){es.forEach(function(e){ if(!e.isIntersecting) return;
      links.forEach(function(a){a.removeAttribute('aria-current');}); var a=map[e.target.id];
      if(a){a.setAttribute('aria-current','true'); var p=a.parentNode; p.scrollLeft=Math.max(0,a.offsetLeft-p.clientWidth/3);} });},{rootMargin:'-40% 0px -55% 0px'});
    Object.keys(map).forEach(function(id){var s=document.getElementById(id); if(s) io.observe(s);});
  })();

  // the values table on a phone: each cell says which Side it is closer to
  document.querySelectorAll('table.values').forEach(function(t){
    var h=t.querySelectorAll('thead th'); t.querySelectorAll('tbody tr').forEach(function(r){
      var c=r.querySelectorAll('td'); if(c[0]) c[0].setAttribute('data-closer',UI.closer_pro||''); if(c[1]) c[1].setAttribute('data-closer',UI.closer_con||'');});
  });

  // ---------- charts ----------
  var NS='http://www.w3.org/2000/svg';
  // a value as the figure gives it (at most two decimals), with the page language's separators
  function nf(v){var p=String(Math.round(Math.abs(v)*100)/100).split('.');
    return (v<0?'−':'')+p[0].replace(/\B(?=(\d{3})+(?!\d))/g,UI.thou)+(p[1]?UI.dec+p[1]:'');}
  function el(tag,attrs,parent,text){var e=document.createElementNS(NS,tag);for(var k in attrs)e.setAttribute(k,attrs[k]);if(text!=null)e.textContent=text;if(parent)parent.appendChild(e);return e;}
  function wrap(s,n){s=String(s); if(s.length<=n) return [s]; var w=s.split(' '), a='', b=''; w.forEach(function(x){ if((a+' '+x).trim().length<=Math.max(n,s.length/2)&&!b) a=(a+' '+x).trim(); else b=(b+' '+x).trim();}); return b?[a,b]:[a];}
  function fitLab(host,labels,W){var t=el('svg',{width:1,height:1,style:'position:absolute;visibility:hidden'},host), m=0;
    labels.forEach(function(ls){ls.forEach(function(l){var x=el('text',{'class':'lbl'},t,l);try{m=Math.max(m,x.getComputedTextLength());}catch(e){}});});
    host.removeChild(t); return Math.min(Math.round(W*0.46),Math.ceil(m)+14);}
  var COL=['var(--data-strong)','var(--data)','var(--data-mid)'];
  function pin(svg,x,y,p){el('circle',{cx:x,cy:y,r:10,fill:p.side==='PRO'?'var(--za)':'var(--proti)'},svg);
    el('text',{x:x,y:y+4.2,'text-anchor':'middle',style:'fill:var(--on-data);font-size:11.5px;font-weight:700'},svg,p.n);}

  function bar(host,f){
    var W=Math.max(280,Math.round(host.clientWidth||600)), cats=f.categories||[], ser=f.series||[], ns=ser.length;
    var labels=cats.map(function(c){return wrap(c,W<460?16:28);}), labW=fitLab(host,labels,W);
    var barH=ns>1?12:18, gap=ns>1?3:0, rowGap=14, pins=f.pins||[], emph=f.emphasis||[];
    var lines=labels.map(function(l){return l.length;});
    var rowH=function(i){return Math.max(ns*barH+(ns-1)*gap,lines[i]*15);};
    var H=cats.reduce(function(s,c,i){return s+rowH(i)+rowGap;},0)-rowGap+4;
    var vals=[]; ser.forEach(function(s){(s.values||[]).forEach(function(v){if(v!=null) vals.push(v);});});
    var hi=Math.max.apply(null,vals.concat([0])), lo=Math.min.apply(null,vals.concat([0])), span=(hi-lo)||1;
    var svg=el('svg',{viewBox:'0 0 '+W+' '+H},host), x1=W-(pins.length?84:56), sx=function(v){return labW+(x1-labW)*(v-lo)/(span*1.08);};
    var x0=sx(0); el('line',{x1:x0,x2:x0,y1:0,y2:H,stroke:'var(--ink)','stroke-width':1},svg);
    var y=0;
    cats.forEach(function(c,i){
      var rh=rowH(i), end=0;
      labels[i].forEach(function(l,j){el('text',{x:labW-10,y:y+rh/2+4.5-(labels[i].length-1)*7.5+j*15,'text-anchor':'end','class':'lbl'},svg,l);});
      var inner=ns*barH+(ns-1)*gap, top=y+(rh-inner)/2;
      ser.forEach(function(s,k){
        var v=(s.values||[])[i]; if(v==null) return;
        var by=top+k*(barH+gap), a=sx(Math.min(0,v)), w=Math.max(1.5,Math.abs(sx(v)-x0));
        var fill=ns>1?COL[Math.min(k,2)]:(emph.indexOf(c)>=0?COL[0]:COL[1]);
        var r=el('rect',{x:a,y:by,width:w,height:barH,fill:fill},svg); el('title',{},r,(s.name?s.name+': ':'')+nf(v)+(f.unit?' '+f.unit:''));
        var t=el('text',{x:a+w+6,y:by+barH/2+4.5,'class':'val',style:'font-size:'+(ns>1?12:13)+'px'},svg,nf(v));
        var tw=0; try{tw=t.getComputedTextLength();}catch(e){} end=Math.max(end,a+w+6+tw);
      });
      pins.filter(function(p){return p.at===c;}).forEach(function(p,j){pin(svg,Math.min(W-11,end+17+j*24),y+rh/2,p);});
      y+=rh+rowGap;
    });
  }

  function ticks(lo,hi,n){var span=hi-lo||1, step=Math.pow(10,Math.floor(Math.log10(span/n))), e=span/n/step;
    step*=e>=5?5:e>=2?2:1; var out=[]; for(var v=Math.ceil(lo/step)*step; v<=hi+1e-9; v+=step) out.push(Math.round(v*1e6)/1e6); return out;}

  function line(host,f){
    var W=Math.max(280,Math.round(host.clientWidth||600)), narrow=W<460, ser=f.series||[], pins=f.pins||[];
    var pts=[]; ser.forEach(function(s){(s.points||[]).forEach(function(p){pts.push(p);});}); pins.forEach(function(p){pts.push(p.at);});
    if(!pts.length) return;
    var xs=pts.map(function(p){return p[0];}), ys=pts.map(function(p){return p[1];});
    var xl=Math.min.apply(null,xs), xh=Math.max.apply(null,xs), yl=Math.min(0,Math.min.apply(null,ys)), yh=Math.max.apply(null,ys)*1.08;
    var H=narrow?210:240, l=52, r=narrow?16:126, t=14, b=f.x_label?42:26;
    var svg=el('svg',{viewBox:'0 0 '+W+' '+H},host);
    var sx=function(v){return l+(W-l-r)*(v-xl)/((xh-xl)||1);}, sy=function(v){return t+(H-t-b)*(1-(v-yl)/((yh-yl)||1));};
    ticks(yl,yh,4).forEach(function(v){el('line',{x1:l,x2:W-r,y1:sy(v),y2:sy(v),stroke:v?'var(--line)':'var(--ink)'},svg);el('text',{x:l-8,y:sy(v)+4,'text-anchor':'end'},svg,nf(v));});
    ticks(xl,xh,Math.max(2,Math.floor((W-l-r)/90))).forEach(function(v){el('text',{x:sx(v),y:H-b+18,'text-anchor':'middle'},svg,nf(v));});
    if(f.x_label) el('text',{x:l,y:H-2,style:'font-size:12px;fill:var(--ink-3)'},svg,f.x_label+(f.y_label?' → '+f.y_label:''));
    ser.forEach(function(s,k){
      var P=(s.points||[]).slice().sort(function(a,b){return a[0]-b[0];}), d=[];
      P.forEach(function(p,i){ if(s.step&&i) d.push([p[0],P[i-1][1]]); d.push(p);});
      el('polyline',{points:d.map(function(p){return sx(p[0])+','+sy(p[1]);}).join(' '),fill:'none',stroke:k?'var(--ink-3)':'var(--data-strong)','stroke-width':k?2:3,'stroke-dasharray':k?'5 4':'','stroke-linejoin':'round'},svg);
      var last=P[P.length-1]; if(!last) return;
      if(narrow) el('text',{x:sx(last[0]),y:sy(last[1])-10,'text-anchor':'end',style:'font-weight:'+(k?600:700)+';fill:var('+(k?'--ink-3':'--ink')+')'},svg,s.name||'');
      else el('text',{x:sx(last[0])+8,y:sy(last[1])+4,style:'font-weight:'+(k?600:700)+';fill:var('+(k?'--ink-3':'--ink')+')'},svg,s.name||'');
    });
    pins.forEach(function(p){pin(svg,sx(p.at[0])+(p.side==='PRO'?4:18),sy(p.at[1])+(p.side==='PRO'?-18:18),p);});
  }

  function draw(){document.querySelectorAll('.chart[data-fig]').forEach(function(h){
    var f=FIG[h.getAttribute('data-fig')]; if(!f) return; h.textContent='';
    if(f.type==='line') line(h,f); else bar(h,f);});}
  var lastW=document.documentElement.clientWidth, tmr;
  draw(); if(document.fonts&&document.fonts.ready) document.fonts.ready.then(draw);
  window.addEventListener('resize',function(){clearTimeout(tmr);tmr=setTimeout(function(){var w=document.documentElement.clientWidth; if(w!==lastW){lastW=w;draw();}},150);});

  // ---------- the source panel: beside the page on a desktop, a bottom sheet on a phone ----------
  var dlg=document.getElementById('evd'), box=document.getElementById('evdIn'), opener=null;
  function close(){ if(!dlg.open) return; dlg.close(); if(opener){opener.setAttribute('aria-expanded','false'); opener.focus(); opener=null;} }
  document.addEventListener('click',function(e){
    var a=e.target.closest&&e.target.closest('a.ev'); if(!a) return;
    var m=(a.getAttribute('href')||'').match(/(E-[A-Z0-9-]+)\.md$/); if(!m||!EV[m[1]]||!dlg.show) return;
    e.preventDefault(); var d=EV[m[1]];
    if(opener) opener.setAttribute('aria-expanded','false');
    opener=a; a.setAttribute('aria-expanded','true');
    var cls=d.audit==='passed'?'ok':(d.audit==='partial'?'part':'');
    var tags='<span class="tag">'+escape_html((UI.tiers||{})[d.tier]||d.tier)+'</span><span class="tag '+cls+'">'+escape_html(UI[d.audit]||d.audit)+'</span>'+
      ((d.cherry&&/^(yes|da)/i.test(d.cherry))?'<span class="tag part">'+escape_html(UI.cherry)+'</span>':'');
    box.innerHTML='<div class="dr-top"><span class="dr-id">'+escape_html(UI.source)+' '+m[1]+'</span><button class="dr-x" type="button" aria-label="'+escape_html(UI.close)+'"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/></svg></button></div>'+
      '<h3 id="evdTitle">'+escape_html(d.title)+'</h3><p class="src">'+escape_html(d.publisher)+(d.published?' · '+escape_html(d.published):'')+'</p>'+
      '<div class="tags">'+tags+'</div><blockquote>'+escape_html(d.quote)+'</blockquote>'+
      (d.translation?'<p class="tr">'+escape_html(UI.translation)+'</p><blockquote>'+escape_html(d.translation)+'</blockquote>':'')+
      '<div class="links">'+(d.url?'<a href="'+escape_html(d.url)+'" target="_blank" rel="noopener">'+escape_html(UI.open)+'</a>':'')+
      '<a href="'+escape_html(a.getAttribute('href'))+'">'+escape_html(UI.file)+'</a></div><p class="note2">'+escape_html(UI.note)+'</p>';
    if(dlg.open) dlg.close(); dlg.show(); dlg.scrollTop=0; var x=box.querySelector('.dr-x'); if(x) x.focus();
  });
  dlg.addEventListener('click',function(e){ if(e.target.closest('.dr-x')) close(); });
  document.addEventListener('keydown',function(e){ if(e.key==='Escape') close(); });
  document.addEventListener('pointerdown',function(e){ if(dlg.open && !dlg.contains(e.target) && !(e.target.closest&&e.target.closest('a.ev'))) close(); });

  var btn=document.getElementById('openAll');
  if(btn) btn.addEventListener('click',function(){
    var open=btn.getAttribute('aria-pressed')!=='true';
    document.querySelectorAll('details.deep').forEach(function(d){d.open=open;});
    btn.setAttribute('aria-pressed',open?'true':'false'); btn.textContent=btn.getAttribute(open?'data-close-label':'data-open-label');
  });
  window.addEventListener('beforeprint',function(){document.querySelectorAll('details.deep').forEach(function(d){d.open=true;});});
})();
"""
