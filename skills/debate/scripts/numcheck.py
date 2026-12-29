"""Numbers in prose, read the way an English or Slovenian writer means them, and matched against the numbers
in the Evidence a sentence cites. Used by report_html.py and short_html.py (the NUMBER check of the Report's
prose and of the figure values in figures.json) and by evidence.py calc.

A number in the Report matches a number in an Evidence file when they are the same quantity once the scale
word ("million", "mio", "milijard" …) is applied, and the Evidence's number rounds to the Report's number at
the Report's precision: "EUR 80 million" matches "79,6 mio EUR", "EUR 1.2 billion" matches "1.195 mio EUR",
and "80" does not match "75". Signs are ignored, because a table's "−53" is the Report's "a loss of 53".
"""
import re
from collections.abc import Collection, Iterable
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

PCT_AFTER = re.compile(r"(?:%|odstot|percent|per cent)", re.I)
# scale words after a number, matched at a word start
SCALES = [
    (re.compile(r"(?:thousands?|k\b|tisoč\w*|tis\.)", re.I), Decimal(10) ** 3),
    (re.compile(r"(?:millions?|mn\b|mio\b|mil\.|m\b|milijon\w*)", re.I), Decimal(10) ** 6),
    (re.compile(r"(?:billions?|bn\b|milijard\w*|mrd\b\.?)", re.I), Decimal(10) ** 9),
]
SPACES = "   "
# a number: digits with optional thousands groups and decimals, in either convention
NUM_RE = re.compile(rf"(?<![\w.,])(?P<num>\d{{1,3}}(?:[.,{SPACES}]\d{{3}})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)(?!\w)")
# what makes a number a reference rather than a quantity: an article, paragraph, point, page, table or line
REF_BEFORE = re.compile(
    r"(?:\b(?:Arts?|Articles?|členi?|člena|členov|členu|odst|odstavek|točk\w*|tč|para|paras|paragraphs?|"
    r"p|pp|pages?|str|strani|lines?|vrstic\w*|no|nr|Table|Tabela|Figure|Slika|Graf|Chart|Section|poglavje|"
    r"batch)\.?|§|No\.|št\.)\s*(?:\d+[a-z]?\s*(?:[,–\-]|and|in|to|do)\s*)*$", re.I)
ID_NEAR = re.compile(r"\b(?:E|R|PRO|CON)-[A-Z0-9-]*$")
MONTHS = (r"January|February|March|April|May|June|July|August|September|October|November|December|"
          r"januar\w*|februar\w*|mar[cč]\w*|april\w*|maj\w*|junij\w*|julij\w*|avgust\w*|septemb\w*|oktob\w*|novemb\w*|decemb\w*")
DATE_RE = re.compile(rf"\b\d{{1,2}}\.\s?\d{{1,2}}\.\s?\d{{4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b\d{{1,2}}\.?\s+(?:{MONTHS})\b", re.I)
EVIDENCE_ID_PATTERN = r"E-(?:PRIMARY|USER|PRO|CON)(?:-[A-Z])?-\d{3}"
LINK_RE = re.compile(rf"\[({EVIDENCE_ID_PATTERN})\]\([^)]*\)|\b({EVIDENCE_ID_PATTERN})\b")


class Num:
    """One number as written in a text, with its readings and what follows it.

    :ivar text: the number as written, such as "1,200".
    :ivar start: the offset of the number in the text it was found in.
    :ivar values: every (value, decimals) the number can mean ("1,200" is 1200 or 1.2).
    :ivar scale: the multiplier of the scale word after the number ("million" is 10**6), or 1.
    :ivar is_percent: whether a percent sign or word follows the number.
    """
    __slots__ = ("text", "start", "values", "scale", "is_percent")

    def __init__(self, text: str, start: int, values: set[tuple[Decimal, int]], scale: Decimal,
                 *, is_percent: bool = False) -> None:
        """Stores the number's written text, its offset in the text, its readings, its scale and its percent flag."""
        self.text, self.start, self.values, self.scale, self.is_percent = text, start, values, scale, is_percent

    def __repr__(self) -> str:
        """Returns the text, the possible values and the scale, for debugging."""
        return f"Num({self.text!r}, {sorted(str(value) for value, _ in self.values)}, scale={self.scale})"


def read_number_values(text: str) -> set[tuple[Decimal, int]]:
    """Returns every (value, decimals) a written number can mean, in the English and the Slovenian convention.

    :param s: the number as written, such as "1.200,5" or "1,200".
    :returns: a set of (value, number of decimals) pairs; empty when the text is no number in either convention.
    """
    text = re.sub(f"[{SPACES}]", "", text)
    if not re.search(r"[.,]", text):
        return {(Decimal(text), 0)}
    readings: set[tuple[Decimal, int]] = set()
    for thousands_separator, decimal_separator in ((",", "."), (".", ",")):
        groups = text.split(decimal_separator)
        if len(groups) > 2:
            continue
        whole, fraction_digits = groups[0], (groups[1] if len(groups) == 2 else "")
        if thousands_separator in fraction_digits:
            continue
        parts = whole.split(thousands_separator)
        if len(parts) > 1 and (not 1 <= len(parts[0]) <= 3 or any(len(part) != 3 for part in parts[1:])):
            continue
        try:
            readings.add((Decimal("".join(parts) + ("." + fraction_digits if fraction_digits else "")), len(fraction_digits)))
        except InvalidOperation:
            continue
    return readings


def _is_reference(masked: str, match: re.Match[str]) -> bool:
    """Returns whether the regex match is a number that names something rather than measuring it.

    Such numbers are an article, page or case number, an ID, a year, a Slovenian ordinal or a vote count.

    :param masked: the text, with dates blanked out.
    :param m: the match of NUM_RE to judge.
    """
    before, after = masked[max(0, match.start() - 40):match.start()], masked[match.end():match.end() + 12]
    if REF_BEFORE.search(before) or ID_NEAR.search(before):
        return True
    if re.fullmatch(r"(?:19|20)\d\d", match["num"]) and not re.match(r"\s?%", after):
        return True  # a year
    if re.match(r"\.(?:\s+[a-zčšž]|,)", after):
        return True  # an ordinal: "25. in 26. člen", "29. decembra", "21., 24. in 56. členu"
    # a case or file number (U-I-79/25), a vote (6:3), a span of years (2024-25), an ID tail
    return bool(re.search(r"(?:[A-Za-z]-|\d/|\d:|(?:19|20)\d\d[-–/])$", before) or re.match(r"[/:]\d", after))


def find_numbers(text: str, *, quantities_only: bool = True) -> list[Num]:
    """Returns the Nums found in a text, in reading order.

    :param text: the text to read.
    :param quantities_only: for prose that cites Evidence, leave out dates, years, IDs and article, page or case
        numbers; an Evidence file keeps every number, so any of them can match.
    """
    masked = DATE_RE.sub(lambda match: " " * len(match.group(0)), text) if quantities_only else text
    found = []
    for match in NUM_RE.finditer(masked):
        if quantities_only and _is_reference(masked, match):
            continue
        values = read_number_values(match["num"])
        if not values:
            continue
        # the scale word after the number, or after the end of its range ("EUR 234-257 million")
        rest = re.sub(r"^\s*[-–]\s*\d[\d.,]*", "", masked[match.end():match.end() + 30]).lstrip()
        scale = next((multiplier for scale_pattern, multiplier in SCALES if scale_pattern.match(rest)), Decimal(1))
        found.append(Num(match["num"], match.start(), values, scale, is_percent=bool(PCT_AFTER.match(rest))))
    return found


def _round_half_up(quantity: Decimal, decimals: int) -> Decimal:
    """Returns the Decimal q rounded half-up to d decimal places."""
    return quantity.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


def number_matches_pool(number: Num, pool: Iterable[Num]) -> bool:
    """Returns whether Num n is one of the Nums in pool: the same quantity, the pool's number rounded to n's precision.

    A pool number without a scale word is also read at n's scale (a table headed "mio EUR").
    """
    for value, decimals in number.values:
        for pooled in pool:
            for pool_scale in ({pooled.scale, number.scale} if pooled.scale == 1 else {pooled.scale}):
                for pooled_value, _ in pooled.values:
                    try:
                        if _round_half_up(abs(pooled_value) * pool_scale / number.scale, decimals) == value:
                            return True
                    except InvalidOperation:
                        continue
    return False


def read_blockquote_section(text: str, name: str) -> str:
    """Returns the blockquoted lines of the "## <name>" section of an Evidence file, joined; "" if it has none."""
    match = re.search(rf"^## {name}\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return " ".join(line.lstrip(">").strip() for line in match.group(1).splitlines() if line.startswith(">")) if match else ""


def evidence_numbers(text: str, *, translation: bool = True) -> list[Num]:
    """Returns every Num in an Evidence file's Quote and Context (both verbatim from the source) and its Translation.

    :param text: the Evidence file's text.
    :param translation: whether to include the Translation section.
    """
    names = ("Quote", "Context") + (("Translation",) if translation else ())
    return [number for name in names for number in find_numbers(read_blockquote_section(text, name), quantities_only=False)]


# A figure in a percent unit may give 37 for the Evidence's fraction 0.37, and one in a share unit 0.37 for its
# 37 %. Other units get no such factor: a scale word converts exactly ("17,9 tisoč" is 17900), and a bare factor
# of 100 or 1000 would let a figure's 6400 or 48000 pass on any "64" or "48" in the Evidence.
PERCENT_UNIT = re.compile(r"%|\bper ?cent|\bodstot", re.I)
SHARE_UNIT = re.compile(r"\b(?:share|rate|ratio|fraction|delež\w*|stopnj\w*)\b", re.I)


def unit_scale(unit: str | None) -> Decimal:
    """Returns the multiplier of the scale word in a figure's unit ("EUR million" is 10**6), or 1 for none."""
    unit = unit or ""
    for match in re.finditer(r"\b(?=\w)", unit):
        for scale_pattern, multiplier in SCALES:
            if scale_pattern.match(unit, match.start()):
                return multiplier
    return Decimal(1)


def value_matches(value: float, unit: str | None, pool: Collection[Num]) -> bool:
    """Returns whether a figure value is one of the Nums in pool, rounded to the value's precision (80.0 is read as 80).

    A percentage may be a fraction in the Evidence, and a share a percentage (see PERCENT_UNIT).

    :param v: the figure value, a JSON number in the figure's unit.
    :param unit: the figure's unit, such as "EUR million".
    :param pool: the Nums of the cited Evidence.
    """
    decimal_value = Decimal(repr(value)).normalize()
    make_number = lambda factor: Num(str(value), 0, {(abs(decimal_value), max(0, -int(decimal_value.as_tuple().exponent)))}, unit_scale(unit) * factor)  # noqa: E731
    if number_matches_pool(make_number(1), pool):
        return True
    if PERCENT_UNIT.search(unit or ""):
        fractions = [pooled for pooled in pool if not pooled.is_percent and all(abs(pooled_value) <= 10 for pooled_value, _ in pooled.values)]
        return number_matches_pool(make_number(Decimal("0.01")), fractions)
    if SHARE_UNIT.search(unit or ""):
        return number_matches_pool(make_number(Decimal(100)), [pooled for pooled in pool if pooled.is_percent])
    return False


SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZČŠŽ(\"“„»*])")


def _load_evidence_pool(pools: dict[str, list[Num] | None], evidence_dir: str | Path, evidence_id: str) -> list[Num] | None:
    """Returns the Nums of one Evidence file, read once and kept in pools; None if the file does not exist.

    :param pools: the cache, from Evidence ID to its Nums (or None), filled in by this call.
    :param evidence_dir: the folder of the Evidence files.
    :param evidence_id: the Evidence ID, such as "E-PRIMARY-001".
    """
    if evidence_id not in pools:
        path = Path(evidence_dir) / f"{evidence_id}.md"
        pools[evidence_id] = evidence_numbers(path.read_text(encoding="utf-8")) if path.exists() else None
    return pools[evidence_id]


def check_prose(text: str, name: str, evidence_dir: str | Path, *, extra_ids: Iterable[str] | None = None,
                first_line: int = 1) -> list[str]:
    """Returns the NUMBER problems of a text: in each sentence (or table row) that cites Evidence, the numbers that
    none of the cited Evidence files states.

    A sentence that cites nothing is not checked; nor is a fenced or HTML block.

    :param text: the prose to check.
    :param name: the file name to show in each problem.
    :param evidence_dir: the folder of the Evidence files.
    :param extra_ids: with these (a case file's Claim: the header's Evidence), every sentence is also checked
        against those Evidence files, cited or not.
    :param first_line: the number of the text's first line in its file.
    :returns: one problem line per sentence with unmatched numbers; empty when there are none.
    """
    pools: dict[str, list[Num] | None] = {}
    problems: list[str] = []
    extra_ids = list(extra_ids or [])

    fence = False
    for line_number, line in enumerate(text.splitlines(), first_line):
        if line.lstrip().startswith("```"):
            fence = not fence
        if fence or line.lstrip().startswith("<"):
            continue
        for sentence in [line] if line.lstrip().startswith("|") else SENTENCE_RE.split(line):
            evidence_ids = list(dict.fromkeys(extra_ids + [link_id or bare_id for link_id, bare_id in LINK_RE.findall(sentence)]))
            known = [pool for evidence_id in evidence_ids if (pool := _load_evidence_pool(pools, evidence_dir, evidence_id)) is not None]
            if not known:
                continue  # cites nothing, or only missing files (reported elsewhere)
            prose = re.sub(r"\]\([^)]*\)", "]", LINK_RE.sub(" ", sentence))
            flat = [number for pool in known for number in pool]
            unmatched_numbers = list(dict.fromkeys(number.text for number in find_numbers(prose) if not number_matches_pool(number, flat)))
            if unmatched_numbers:
                problems.append(f"NUMBER {name}:{line_number}: {', '.join(unmatched_numbers)} {'is' if len(unmatched_numbers) == 1 else 'are'} in none of "
                                f"{', '.join(evidence_ids)}")
    return problems
