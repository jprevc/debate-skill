#!/usr/bin/env python3
"""Rebuild ledger.md for a debate folder and check Evidence integrity.

Usage: python3 ledger.py <debate-folder>

Writes <debate-folder>/ledger.md and prints problems to stdout, one per line:
  DANGLING    a case file cites an Evidence ID that has no file (possible fabrication)
  UNCITED     an Evidence file no Claim or response cites (case files archived in history/<N>/ by a
              revision count as citing; they are not checked otherwise). A calc cites its inputs, and
              DANGLING names the calc when an input has no file
  SECTION     a case file lacks a required template heading (headings stay in English)
  BADCLAIM    a Claim line breaks the format in reference/evidence.md, names an unknown
              Dimension, uses another prefix, or lacks the Evidence its type needs
  DUPLICATE   a Claim ID is defined twice in one case file
  BADRESPONSE a "**Re ...**" line breaks the response format
  UNANSWERED  a Rebuttal has no response to an opposing Opening Claim
  BADREQUEST  an Evidence Request line breaks the format
  BADAUDIT    an audited Evidence file lacks a valid Result, Quote found, Cherry-picked or
              Source Tier value
  TIERMIX     Evidence quoted from the same cached source got different Source Tiers
  CONFRONTATION
              outputs/confrontation.md (when it exists) cites a Claim or response its turn's Side
              didn't make at that Stage in that Dimension, leaves one out of both its lists, paraphrases
              more than 3, cites Evidence that is missing, failed the Audit or isn't cited by what it
              paraphrases, breaks the turn format or order, or misses a Dimension; or a
              confrontation-<lang>.md doesn't mirror it
Exit code 0 after a run; problems are for the orchestrator to act on. Exit code 2, with nothing
written, when the argument is missing or the folder has no evidence/.
"""
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

ID_RE = re.compile(r"\bE-(?:PRIMARY|USER|PRO|CON)(?:-[A-Z])?-\d{3}\b")
CASE_RE = re.compile(r"^[124]-(opening|rebuttal|rejoinder)-")


@dataclass(frozen=True)
class EvidenceFile:
    """One evidence/E-*.md file: its parsed frontmatter and full text."""
    frontmatter: dict[str, str]
    text: str


@dataclass(frozen=True)
class RecordItem:
    """A Claim or response in the record: its Dimension and the Evidence IDs it cites."""
    dim: str
    evidence: set[str]


class Turn(TypedDict):
    """One turn of a debate case file: its side, stage, label, line number, text, the items shown and hidden, and whether it ends with a valid ID line (`idline`)."""
    side: str  # PRO | CON
    stage: str  # opening | rebuttal | rejoinder
    label: str
    line: int
    text: str
    shown: list[str]  # items such as "PRO-1" or "Re CON-3"
    hidden: list[str]
    idline: bool  # False when the turn does not end with a valid ID line


class Section(TypedDict):
    """One dimension's section of a case file: its dimension name, line number and Turns."""
    dim: str
    line: int
    turns: list[Turn]


def frontmatter(text: str) -> dict[str, str]:
    """Returns the `key: value` fields of a Markdown file's front matter, without trailing comments; empty when there is none."""
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    fields: dict[str, str] = {}
    if match:
        for line in match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip()] = re.sub(r"\s+#\s.*$", "", value).strip()
    return fields


def audit_field(text: str, name: str) -> str:
    """Returns the value of the `- name:` audit line in an Evidence file, or an empty string when it is missing, blank or still a placeholder."""
    match = re.search(rf"^- {re.escape(name)}:[ \t]*(.*)$", text, re.M)
    if not match or not match.group(1).strip() or match.group(1).startswith("<"):
        return ""
    return match.group(1).strip()


EVIDENCE_ID_PATTERN = r"E-(?:PRIMARY|USER|PRO|CON)(?:-[A-Z])?-\d{3}"
CLAIM_ID_PATTERN = r"(?:PRO|CON)(?:-[A-Z])?-\d+"
CLAIM_RE = re.compile(
    rf"^\*\*(?P<id>{CLAIM_ID_PATTERN})\*\* · Dimension: (?P<dim>.+?) · Type: (?P<type>Factual|Predictive|Value|Inference)"
    rf"(?: · Evidence: (?P<ev>{EVIDENCE_ID_PATTERN}(?:, {EVIDENCE_ID_PATTERN})*))?(?: · Pending Evidence: (?P<pend>R-{CLAIM_ID_PATTERN}(?:, R-{CLAIM_ID_PATTERN})*))?\s*$")
RESP_RE = re.compile(rf"^\*\*Re (?P<id>{CLAIM_ID_PATTERN})\*\* · (?:Rebut|Mitigate|Concede)(?: · Evidence: {EVIDENCE_ID_PATTERN}(?:, {EVIDENCE_ID_PATTERN})*)?\s*$")
REQ_RE = re.compile(rf"^\*\*R-{CLAIM_ID_PATTERN}\*\* · Priority: (?:critical|nice-to-have) · For: {CLAIM_ID_PATTERN}(?:, {CLAIM_ID_PATTERN})*\s*$")
FILE_RE = re.compile(r"^(?P<n>[124])-(?P<stage>opening|rebuttal|rejoinder)-(?P<side>pro|con)(?:-(?P<g>[a-z]))?$")
SECTIONS = {
    "opening": ["## Summary", "## Arguments the user has heard", "## Proposed Dimensions", "## Evidence Requests"],
    "rebuttal": ["## Summary", "## Arguments the user has heard", "## Evidence Requests"],
    "rejoinder": ["## Summary", "## Arguments the user has heard", "## Evidence audit follow-up", "## Evidence Requests"],
}


AUDIT_VALUES = {"Result": ("passed", "partial", "failed"), "Quote found": ("yes", "partially", "no"),
                "Cherry-picked": ("no", "partly", "yes"), "Source Tier": tuple("ABCD")}


def audit_result(text: str) -> str:
    """The Auditor's Result, or "not audited"; "unparsed" when the Result line is missing or malformed."""
    if not audit_field(text, "Quote found"):
        return "not audited"
    match = re.match(r"(passed|partial|failed)\b", audit_field(text, "Result"), re.I)
    return match.group(1).lower() if match else "unparsed"


def check_audits(evidence: Mapping[str, EvidenceFile]) -> list[str]:
    """Returns the problems found in the audited Evidence files: audit fields whose values are not among the allowed ones."""
    problems: list[str] = []
    for evidence_id, evidence_file in evidence.items():
        text = evidence_file.text
        if not audit_field(text, "Quote found") and not audit_field(text, "Result"):
            continue
        for field, allowed in AUDIT_VALUES.items():
            value = audit_field(text, field)
            if not re.match(rf"(?:{'|'.join(allowed)})\b", value, re.I if field != "Source Tier" else 0):
                problems.append(f"BADAUDIT {evidence_id}: {field} should start with {' | '.join(allowed)}, is '{value[:40]}'")
    return problems


def dimensions(folder: Path) -> set[str]:
    """Returns the dimension names listed in the motion file, or an empty set when there is no motion file."""
    motion_path = folder / "motion.md"
    if not motion_path.exists():
        return set()
    text = motion_path.read_text(encoding="utf-8")
    dimensions_section = re.search(r"^## Dimensions\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return {dimension.strip() for dimension in re.findall(r"^\s*\d+\.\s+\*\*(.+?)\*\*", dimensions_section.group(1) if dimensions_section else "", re.M)}


def check_cases(folder: Path) -> list[str]:
    """Returns the problems found in the case files of a debate folder: claim IDs, openings and the answers to them."""
    problems: list[str] = []
    defined: dict[str, str] = {}  # Claim ID -> file:line
    opening_claims: dict[tuple[str, str | None], list[str]] = {}
    answered: dict[tuple[str, str | None], set[str]] = {}
    known_dimensions = dimensions(folder)
    for case_path in sorted(folder.glob("*.md")):
        file_match = FILE_RE.match(case_path.stem)
        if not file_match:
            continue
        text = case_path.read_text(encoding="utf-8")
        lines = text.splitlines()
        headings = {line.strip() for line in lines if line.startswith("## ")}
        for heading in SECTIONS[file_match["stage"]]:
            if heading not in headings:
                problems.append(f"SECTION {case_path.name}: missing '{heading}'")
        prefix = file_match["side"].upper() + (f"-{file_match['g'].upper()}" if file_match["g"] else "")
        key = (file_match["side"], file_match["g"])
        for line_number, line in enumerate(lines, 1):
            if re.match(rf"^\*\*{CLAIM_ID_PATTERN}\*\*", line):
                match = CLAIM_RE.match(line)
                if not match:
                    problems.append(f"BADCLAIM {case_path.name}:{line_number}: format — {line[:120]}")
                    continue
                claim_id = match["id"]
                if not re.fullmatch(rf"{prefix}-\d+", claim_id):
                    problems.append(f"BADCLAIM {case_path.name}:{line_number}: {claim_id} does not use this file's prefix {prefix}")
                if known_dimensions and match["dim"] not in known_dimensions:
                    problems.append(f"BADCLAIM {case_path.name}:{line_number}: {claim_id} names unknown Dimension '{match['dim']}'")
                if match["type"] != "Value" and not (match["ev"] or match["pend"]):
                    problems.append(f"BADCLAIM {case_path.name}:{line_number}: {claim_id} is {match['type']} but cites no Evidence")
                # A later Stage may restate a Claim under its existing ID (the restatement
                # supersedes); only a second definition within one file is a duplicate.
                if claim_id in defined and defined[claim_id].split(":")[0] == case_path.name:
                    problems.append(f"DUPLICATE {claim_id}: {defined[claim_id]} and {case_path.name}:{line_number}")
                defined[claim_id] = f"{case_path.name}:{line_number}"
                if file_match["stage"] == "opening":
                    opening_claims.setdefault(key, []).append(claim_id)
            elif line.startswith("**Re "):
                match = RESP_RE.match(line)
                if not match:
                    problems.append(f"BADRESPONSE {case_path.name}:{line_number}: {line[:120]}")
                elif file_match["stage"] == "rebuttal":
                    answered.setdefault(key, set()).add(match["id"])
            elif line.startswith("**R-") and not REQ_RE.match(line):
                problems.append(f"BADREQUEST {case_path.name}:{line_number}: {line[:120]}")
    for (side, variant), answered_ids in answered.items():
        opposing_key = ("con" if side == "pro" else "pro", variant)
        missing = [claim_id for claim_id in opening_claims.get(opposing_key, []) if claim_id not in answered_ids]
        if missing:
            name = f"2-rebuttal-{side}{'-' + variant if variant else ''}.md"
            problems.append(f"UNANSWERED {name}: {', '.join(missing)}")
    return problems


# ---------- the Confrontation (outputs/confrontation.md) ----------

SIDES = ("PRO", "CON")
STAGES = ("opening", "rebuttal", "rejoinder")
# Turn header words, canonical key -> the words accepted for it (English, Slovenian)
SIDE_WORDS = {"PRO": ("Pro", "Za"), "CON": ("Con", "Proti")}
STAGE_WORDS = {"opening": ("Opening", "Uvodni nastop"), "rebuttal": ("Rebuttal", "Odgovor"), "rejoinder": ("Rejoinder", "Replika")}
NOT_SHOWN_WORDS = ("Not shown", "Ni prikazano")


def any_word(words: Mapping[str, Iterable[str]]) -> str:
    """A regex alternative of every word in a {key: words} map."""
    return "|".join(re.escape(word) for group_words in words.values() for word in group_words)


TURN_RE = re.compile(rf"^\*\*(?P<side>{any_word(SIDE_WORDS)}) · (?P<stage>{any_word(STAGE_WORDS)})\*\*\s*$")
# a bold line that starts with a Side word but is not a valid turn header ("**Pro · Rebuttal:**")
NEAR_TURN_RE = re.compile(rf"^\*\*(?:{any_word(SIDE_WORDS)})\b.*\*\*\s*$")
ITEM = rf"(?:Re )?{CLAIM_ID_PATTERN}"
IDLINE_RE = re.compile(rf"^\((?P<shown>{ITEM}(?:, {ITEM})*)(?:; (?:{'|'.join(NOT_SHOWN_WORDS)}): (?P<hidden>{ITEM}(?:, {ITEM})*))?\)\s*$")
# A Claim header as the record holds it; a restatement may carry a note after the ID ("**CON-A-2 (restated)**")
CLAIM_ANY_RE = re.compile(rf"^\*\*(?P<id>{CLAIM_ID_PATTERN})(?: \([^)]*\))?\*\* · Dimension: (?P<dim>.+?) · Type: \w+(?P<rest>.*)$")
RESP_ANY_RE = re.compile(rf"^\*\*Re (?P<id>{CLAIM_ID_PATTERN})\*\* · (?:Rebut|Mitigate|Concede)(?P<rest>.*)$")


def _canonical_key(word: str, words: Mapping[str, Iterable[str]]) -> str:
    return next(key for key, accepted_words in words.items() if word in accepted_words)


def parse_confrontation(text: str) -> list[Section]:
    """Sections of a Confrontation: [{dim, line, turns: [{side, stage, label, line, text, shown, hidden, idline}]}].
    side is PRO | CON and stage opening | rebuttal | rejoinder; shown and hidden list items such as
    "PRO-1" or "Re CON-3"; idline is False when the turn does not end with a valid ID line."""
    sections: list[Section] = []
    bodies: dict[int, list[str]] = {}  # a Turn's line number -> its raw lines
    turn: Turn | None = None
    for line_number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            sections.append({"dim": line[3:].strip(), "line": line_number, "turns": []})
            turn = None
        elif (match := TURN_RE.match(line)) and sections:
            turn = {"side": _canonical_key(match["side"], SIDE_WORDS), "stage": _canonical_key(match["stage"], STAGE_WORDS), "label": f"{match['side']} · {match['stage']}", "line": line_number,
                    "text": "", "shown": [], "hidden": [], "idline": False}
            bodies[line_number] = []
            sections[-1]["turns"].append(turn)
        elif turn is not None:
            bodies[turn["line"]].append(line)
    for section in sections:
        for parsed_turn in section["turns"]:
            lines = [line for line in bodies[parsed_turn["line"]] if line.strip() and not line.lstrip().startswith("<!--")]
            match = IDLINE_RE.match(lines[-1].strip()) if lines else None
            if match:
                parsed_turn["idline"] = True
                parsed_turn["shown"] = match["shown"].split(", ")
                parsed_turn["hidden"] = match["hidden"].split(", ") if match["hidden"] else []
                lines = lines[:-1]
            parsed_turn["text"] = "\n".join(lines)
    return sections


def record_items(folder: Path) -> dict[tuple[str, str], dict[str, RecordItem]]:
    """What each Side said at each Stage: {(side, stage): {item: RecordItem}}, where an item is a
    Claim ID ("PRO-3") or a response ("Re CON-3"). A response's Dimension is that of the Claim it answers."""
    unresolved_items: dict[tuple[str, str], dict[str, tuple[str | None, set[str]]]] = {}  # a response's dim is None until resolved
    claim_dim: dict[str, str] = {}
    for case_path in sorted(folder.glob("*.md")):
        file_match = FILE_RE.match(case_path.stem)
        if not file_match:
            continue
        key = (file_match["side"].upper(), file_match["stage"])
        for line in case_path.read_text(encoding="utf-8").splitlines():
            if match := CLAIM_ANY_RE.match(line):
                claim_dim.setdefault(match["id"], match["dim"].strip())
                unresolved_items.setdefault(key, {})[match["id"]] = (match["dim"].strip(), set(ID_RE.findall(match["rest"])))
            elif match := RESP_ANY_RE.match(line):
                unresolved_items.setdefault(key, {})[f"Re {match['id']}"] = (None, set(ID_RE.findall(match["rest"])))
    return {key: {item: RecordItem(claim_dim.get(item[3:], "?") if dim is None else dim, evidence_ids) for item, (dim, evidence_ids) in items_by_name.items()}
            for key, items_by_name in unresolved_items.items()}


def check_mirror(original: list[Section], path: Path) -> list[str]:
    """A translated Confrontation has the original's sections and turns, with the same IDs and Evidence."""
    def shape(turn: Turn) -> tuple[str, str, list[str], list[str], list[str]]:
        return turn["side"], turn["stage"], turn["shown"], turn["hidden"], sorted(set(ID_RE.findall(turn["text"])))
    sections = parse_confrontation(path.read_text(encoding="utf-8"))
    if len(sections) != len(original):
        return [f"CONFRONTATION {path.name}: {len(sections)} sections, but confrontation.md has {len(original)}"]
    problems: list[str] = []
    for section, original_section in zip(sections, original, strict=False):
        if [shape(turn) for turn in section["turns"]] == [shape(turn) for turn in original_section["turns"]]:
            continue
        mismatched_turn = next((turn for turn, original_turn in zip(section["turns"], original_section["turns"], strict=False) if shape(turn) != shape(original_turn)), None)
        where = f"{mismatched_turn['line']}: {section['dim']}, {mismatched_turn['label']}" if mismatched_turn else f"{section['line']}: {section['dim']}"
        problems.append(f"CONFRONTATION {path.name}:{where}: does not mirror '{original_section['dim']}' in confrontation.md "
                        "(turns, IDs and Evidence must be the same)")
    return problems


def check_confrontation(folder: Path, output_dir: Path, evidence: Mapping[str, EvidenceFile]) -> list[str]:
    """CONFRONTATION problems in outputs/confrontation.md; evidence is {id: EvidenceFile}."""
    path = output_dir / "confrontation.md"
    if not path.exists():
        return []
    problems: list[str] = []
    items = record_items(folder)
    known_dimensions = dimensions(folder)
    text = path.read_text(encoding="utf-8")
    sections = parse_confrontation(text)
    for line_number, line in enumerate(text.splitlines(), 1):
        if NEAR_TURN_RE.match(line) and not TURN_RE.match(line):
            problems.append(f"CONFRONTATION {path.name}:{line_number}: '{line.strip()}' is not a turn header; write **<Side> · <Stage>**, e.g. **Pro · Rebuttal**")
    order = [(stage, side) for stage in STAGES for side in SIDES]
    for section in sections:
        dim = section["dim"]
        if known_dimensions and dim not in known_dimensions:
            problems.append(f"CONFRONTATION {path.name}:{section['line']}: '{dim}' is not a Dimension in motion.md")
        last = -1
        for section_turn in section["turns"]:
            name = f"{section_turn['side'].title()} {section_turn['stage'].title()}"
            where = f"CONFRONTATION {path.name}:{section_turn['line']}: {dim}, {name}"
            position = order.index((section_turn["stage"], section_turn["side"]))
            if position <= last:
                problems.append(f"{where}: out of record order (Pro, then Con, at Opening, Rebuttal, Rejoinder), or a second {name} turn")
            last = max(last, position)
            if not section_turn["idline"]:
                problems.append(f"{where}: does not end with an ID line, e.g. (PRO-1, Re CON-2; Not shown: PRO-3)")
            if len(section_turn["shown"]) > 3:
                problems.append(f"{where}: paraphrases {len(section_turn['shown'])} items; at most 3, the rest go under Not shown")
        turns = {(section_turn["side"], section_turn["stage"]): section_turn for section_turn in section["turns"]}
        for stage in STAGES:
            for side in SIDES:
                said = {item: record_item for item, record_item in items.get((side, stage), {}).items() if record_item.dim == dim}
                name = f"{side.title()} {stage.title()}"
                turn = turns.get((side, stage))
                if turn is None:
                    if said:
                        problems.append(f"CONFRONTATION {path.name}:{section['line']}: {dim}: no {name} turn, but the record has {', '.join(said)}")
                    continue
                where = f"CONFRONTATION {path.name}:{turn['line']}: {dim}, {name}"
                for item in turn["shown"] + turn["hidden"]:
                    if item not in said:
                        problems.append(f"{where}: {item} is not a {side.title()} {stage} item in this Dimension")
                missing = [item for item in said if item not in turn["shown"] + turn["hidden"]]
                if missing:
                    problems.append(f"{where}: {', '.join(missing)} neither paraphrased nor listed under Not shown")
                backing = {cited_id for item in turn["shown"] if item in said for cited_id in said[item].evidence}
                for evidence_id in dict.fromkeys(ID_RE.findall(turn["text"])):
                    if evidence_id not in evidence:
                        problems.append(f"{where}: {evidence_id} has no Evidence file")
                    elif audit_result(evidence[evidence_id].text) == "failed":
                        problems.append(f"{where}: {evidence_id} failed the Audit")
                    elif evidence_id not in backing:
                        problems.append(f"{where}: {evidence_id} is cited by none of {', '.join(turn['shown']) or 'the items it paraphrases'}")
    for translation_path in sorted(output_dir.glob("confrontation-*.md")):
        if re.fullmatch(r"confrontation-[a-z]{2,3}", translation_path.stem):  # a translation; not the Checker's confrontation-check.md
            problems += check_mirror(sections, translation_path)
    covered = {section["dim"] for section in sections}
    for dimension in sorted({record_item.dim for items_of_stage in items.values() for record_item in items_of_stage.values()} - covered):
        if not known_dimensions or dimension in known_dimensions:
            problems.append(f"CONFRONTATION {path.name}: Dimension '{dimension}' has Claims in the record but no section")
    return problems


def main() -> None:
    """Checks a debate folder and prints the problems found; exits with status 2 on bad usage."""
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    if len(sys.argv) != 2:
        print("Usage: python3 ledger.py <debate-folder>", file=sys.stderr)
        sys.exit(2)
    folder = Path(sys.argv[1])
    folder = folder / "agent" if (folder / "agent").is_dir() else folder  # a project folder, or its agent/
    evidence_dir = folder / "evidence"
    if not evidence_dir.is_dir():
        print(f"{folder} is not a debate folder: it has no evidence/", file=sys.stderr)
        sys.exit(2)
    evidence: dict[str, EvidenceFile] = {}
    for file_path in sorted(evidence_dir.glob("E-*.md")) if evidence_dir.exists() else []:
        text = file_path.read_text(encoding="utf-8")
        evidence[file_path.stem] = EvidenceFile(frontmatter(text), text)

    cited_by: dict[str, set[str]] = {}  # evidence id -> set of case files
    # a revision archives the case files it replaces in history/<N>/; the earlier Report still cites their Evidence
    for file_path in sorted(folder.glob("*.md")) + sorted(folder.glob("history/*/*.md")):
        if not CASE_RE.match(file_path.name):
            continue
        name = file_path.relative_to(folder).with_suffix("").as_posix()
        for evidence_id in ID_RE.findall(file_path.read_text(encoding="utf-8")):
            cited_by.setdefault(evidence_id, set()).add(name)

    for evidence_id, evidence_file in evidence.items():
        frontmatter_fields = evidence_file.frontmatter  # a calc cites the Evidence it computes from
        if frontmatter_fields.get("kind") == "calc":
            for input_id in ID_RE.findall(frontmatter_fields.get("inputs", "")):
                cited_by.setdefault(input_id, set()).add(evidence_id)

    ledger_rows = []
    for evidence_id, evidence_file in evidence.items():
        frontmatter_fields, text = evidence_file.frontmatter, evidence_file.text
        ledger_rows.append(
            "| [{id}](evidence/{id}.md) | {by} | {title} | {pub} | {tier} | {found} | {cited} |".format(
                id=evidence_id,
                by=frontmatter_fields.get("added_by", ""),
                title=frontmatter_fields.get("title", "").replace("|", "/"),
                pub=frontmatter_fields.get("publisher", "").replace("|", "/"),
                tier=audit_field(text, "Source Tier") or "—",
                found=audit_result(text),
                cited=", ".join(sorted(cited_by.get(evidence_id, []))) or "—",
            )
        )

    ledger_lines = [
        "# Evidence Ledger",
        "",
        "Generated by scripts/ledger.py — do not edit by hand.",
        "",
        f"Total: {len(evidence)}",
        "",
        "| ID | Added by | Title | Publisher | Tier | Audit | Cited in |",
        "|---|---|---|---|---|---|---|",
        *ledger_rows,
        "",
    ]
    (folder / "ledger.md").write_text("\n".join(ledger_lines), encoding="utf-8")

    for evidence_id in sorted(set(cited_by) - set(evidence)):
        print(f"DANGLING {evidence_id} cited in {', '.join(sorted(cited_by[evidence_id]))}")
    for evidence_id in sorted(set(evidence) - set(cited_by)):
        if not evidence_id.startswith("E-PRIMARY"):
            print(f"UNCITED {evidence_id}")
    for problem in check_cases(folder):
        print(problem)
    for problem in check_audits(evidence):
        print(problem)
    output_dir = folder.parent / "outputs" if folder.name == "agent" else folder  # an older flat folder holds its outputs
    for problem in check_confrontation(folder, output_dir, evidence):
        print(problem)
    tiers: dict[str, dict[str, list[str]]] = {}  # source_file -> {tier: [ids]}
    for evidence_id, evidence_file in evidence.items():
        frontmatter_fields, text = evidence_file.frontmatter, evidence_file.text
        tier, source_file = audit_field(text, "Source Tier")[:1], frontmatter_fields.get("source_file", "")
        if tier and source_file:
            tiers.setdefault(source_file, {}).setdefault(tier, []).append(evidence_id)
    for source_file, by_tier in sorted(tiers.items()):
        if len(by_tier) > 1:
            detail = "; ".join(f"{tier}: {', '.join(evidence_ids)}" for tier, evidence_ids in sorted(by_tier.items()))
            print(f"TIERMIX {source_file} — {detail}")
    print(f"ledger.md written: {len(evidence)} Evidence")


if __name__ == "__main__":
    main()
