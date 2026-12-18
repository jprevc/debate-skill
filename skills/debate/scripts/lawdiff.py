"""A Slovenian bill's amending articles applied to the consolidated law they amend (PIS), article by article.
Used by evidence.py lawdiff, which caches each amended article before and after.

Amending acts phrase their changes in a few set ways ("se spremeni tako, da se glasi", "se črta", "za … se doda",
"se nadomesti z"). apply_amendment reads those and raises Unparsed on anything else, or on a change it can't place
exactly, so that the caller shows the article in force and the amending article as both full texts instead.
"""
import re
import unicodedata
from typing import Any

ARTICLE_NUM = r"\d+\.[a-zčšž]?"  # "2.", "3.a"
ARTICLE_HEAD = re.compile(rf"^({ARTICLE_NUM}) člen$")
LAW_NOISE = re.compile(r"^(Sodna praksa|Opomba:|3\d{4}[A-Z]\d{4}$)")
AMENDING_ACT = re.compile(r"^\d{4}-\d{2}-\d+\S*Zakon")  # PIS lists the amending acts' own provisions after the law
# the act's citation that opens the first amending article: "V Zakonu o … (Uradni list RS, št. …) "
ACT_CITATION = re.compile(r"^V Zakonu o [^(]*\((?:[^()]|\([^()]*\))*\) ")
# an act's abbreviation in brackets: "(ZDoh-2)", "(ZIURS)"
ABBREVIATION = re.compile(r"\(([A-ZČŠŽ]{2,}[A-Za-zČŠŽčšž]*(?:-\d+[A-Za-z]*)?)\)")

ORDINALS = ["prv", "drug", "tretj", "četrt", "pet", "šest", "sedm", "osm", "devet", "deset", "enajst", "dvanajst",
            "trinajst", "štirinajst", "petnajst", "šestnajst", "sedemnajst", "osemnajst", "devetnajst", "dvajset"]
# an ordinal number word in any case and gender: "tretji", "drugem", "četrtega"
ORDINAL = rf"(?:{'|'.join(sorted(ORDINALS, key=len, reverse=True))})(?:i|em|ega|im|a|e|o|ih|ima)?\b"
ORDINAL_LIST = rf"{ORDINAL}(?:(?:, | in | do ){ORDINAL})*"  # "tretji, četrti in peti", "osmi do enajsti"
# the noun before a quoted text that is struck out or replaced: "besedilo »…«", "stopnja »…«"
QUOTED_NOUN = r"(?:besedilo|beseda|besedi|besede|stopnja|število|znesek|kratica|letnica|datum)"
# the same nouns after "z"/"s", before the replacement text: "z besedilom »…«", "s stopnjo »…«"
QUOTED_NOUN_WITH = r"(?:besedilom|besedo|besedama|besedami|stopnjo|številom|zneskom|kratico|letnico|datumom)"
NUMBERED = re.compile(r"^\((\d+)\) ")


class Unparsed(Exception):
    """An amending article lawdiff can't apply; it is shown as both full texts."""


def _with_trailing_dot(number: str) -> str:
    return number if "." in number else number + "."


def one_line(text: str) -> str:
    """Returns the text with every run of whitespace collapsed to one space."""
    return re.sub(r"\s+", " ", text).strip()


def strip_act_citation(body: str) -> str:
    """An amending article's text on one line, without the act's citation that opens the first one."""
    return ACT_CITATION.sub("", one_line(body))


def law_articles(lines: list[str]) -> dict[str, Any]:
    """{'2.': {'num', 'title', 'paras'}} from a PIS consolidated text: each article's first appearance, up to the
    amending acts' provisions. A paragraph starts with (n); bullets and table rows join the paragraph above."""
    articles: dict[str, Any] = {}
    current_article = None
    for line in lines:
        if AMENDING_ACT.match(line):
            break
        match = ARTICLE_HEAD.match(line)
        if match:
            current_article = None if match[1] in articles else articles.setdefault(match[1], {"num": match[1], "title": "", "paras": []})
            continue
        if current_article is None or LAW_NOISE.match(line):
            continue
        if re.match(r"^[IVXLC]+\.( |$)|.*\bpoglavje:", line):
            continue  # a chapter heading between articles
        if line.startswith("(") and not re.match(r"^\(\d+\) ", line) and not current_article["title"] and not current_article["paras"]:
            current_article["title"] = line
        elif re.match(r"^\(\d+\) ", line) or not current_article["paras"]:
            current_article["paras"].append(line)
        else:
            current_article["paras"][-1] += " " + line
    return articles


def bill_articles(lines: list[str]) -> list[tuple[str, str]]:
    """[(num, body)] of a bill: an article heading stands alone at the end of a paragraph, outside quotation marks
    (a PDF extract may run it on after the previous paragraph's text)."""
    text = "\n".join(lines)
    heads = []
    for match in re.finditer(rf"(?:(?<=\n)|(?<=^)|(?<=[.:«] )|(?<=[A-ZČŠŽ] ))({ARTICLE_NUM}) člen(?=\n|$)", text):
        before = text[:match.start()]
        if before.count("»") <= before.count("«"):
            heads.append(match)
    bodies = [text[match.end():(heads[index + 1].start() if index + 1 < len(heads) else len(text))] for index, match in enumerate(heads)]
    # a part or section heading ("TRETJI DEL", "2. ZAKON O DAVKIH") closes the body of the article before it
    tail = re.compile(r"(?:\s+(?:\d+\.\s+)?[A-ZČŠŽ]{2,}(?:[ ,]+[A-ZČŠŽ]{1,}\.?)+)+\s*$")
    return [(match[1], tail.sub("", body).strip()) for match, body in zip(heads, bodies, strict=True)]


def act_name(text: str) -> str:
    """'Zakon o dohodnini (ZDoh-2) (PISRS)' and 'V Zakonu o dohodnini (Uradni list …' -> 'o dohodnini'."""
    text = one_line(unicodedata.normalize("NFKC", text).replace("­", "").casefold())
    match = re.search(r"\bzakon\w* (o .*?)\s*(?:\(|$)", text, re.I)
    return match[1] if match else ""


def act_section(articles: list[tuple[str, str]], name: str, *, wanted: str | None = None) -> list[tuple[str, str]]:
    """The bill's amending articles on the act called `name`: from the article that cites it ("V Zakonu o …
    (Uradni list …)") up to the next act's first article or the first article with a title (a provision of the
    bill's own, not an amendment). With `wanted` ("15,16,17"), exactly those articles."""
    if wanted:
        keep = {_with_trailing_dot(wanted_number.strip()) for wanted_number in wanted.split(",") if wanted_number.strip()}
        return [(number, body) for number, body in articles if number in keep]
    section_articles: list[tuple[str, str]] = []
    for number, body in articles:
        cites = re.match(r"^V Zakonu o ", body)
        if section_articles and (cites or body.startswith("(")):
            break
        if section_articles or (cites and act_name(body.split(")", 1)[0]) == name):
            section_articles.append((number, body))
    return section_articles


def abbreviation(title: str | None, lines: list[str]) -> str:
    """The act's abbreviation, from its title or else from the first lines of its text; '' if neither has one."""
    match = ABBREVIATION.search(title or "") or next((match for line in lines[:30] if (match := ABBREVIATION.search(line))), None)
    return match[1] if match else ""


def amended_article(body: str) -> str:
    """The law article an amending article amends, for showing it when it can't be applied: the one its
    'V N. členu' names, else the first article it mentions; '?' if none."""
    text, _ = quoted(strip_act_citation(body))
    reference = re.search(rf"\bv ({ARTICLE_NUM}) členu\b", text, re.I) or re.search(rf"({ARTICLE_NUM}) člen", text)
    return reference[1] if reference else "?"


def quoted(body: str) -> tuple[str, list[str]]:
    """The body with each top-level »…« replaced by ⟦i⟧, and the quoted texts."""
    outside_text = ""
    quotes: list[str] = []
    depth, quoted_buffer = 0, ""
    for character in body:
        if character == "»":
            if depth:
                quoted_buffer += character
            depth += 1
        elif character == "«" and depth:
            depth -= 1
            if depth:
                quoted_buffer += character
            else:
                outside_text += f"⟦{len(quotes)}⟧"
                quotes.append(quoted_buffer)
                quoted_buffer = ""
        elif depth:
            quoted_buffer += character
        else:
            outside_text += character
    return outside_text, quotes


def _split_numbered_paragraphs(text: str) -> list[str]:
    """Split a new text into its paragraphs (1), (2) … : a marker counts only in sequence, so a reference to
    'točka (12)' inside a sentence doesn't start a paragraph."""
    text, starts, expected_number, position = one_line(text), [], 1, 0
    while (match := re.compile(rf"(?:^|(?<= ))\({expected_number}\) ").search(text, position)):
        starts.append(match.start())
        position, expected_number = match.end(), expected_number + 1
    if not starts:
        return [text] if text else []
    head = [text[:starts[0]].strip()] if starts[0] else []
    return head + [text[start:end].strip() for start, end in zip(starts, starts[1:] + [len(text)], strict=True)]


def _new_article(text: str) -> tuple[str, list[str]]:
    """(title, paragraphs) of an article quoted in the bill."""
    text = one_line(text)
    match = re.match(rf"^{ARTICLE_NUM} člen (\([^()]*\) )?", text)
    if match:
        return (match[1] or "").strip(), _split_numbered_paragraphs(text[match.end():])
    return "", _split_numbered_paragraphs(text)


def render_article(number: str, title: str, paras: list[str]) -> str:
    """Returns an article as one line: its number and title followed by its paragraphs, skipping empty parts."""
    return " ".join(part for part in [f"{number} člen", title, *paras] if part)


def _ordinal_value(word: str) -> int:
    word = word.lower()
    return next(index + 1 for index, stem in sorted(enumerate(ORDINALS), key=lambda indexed_stem: -len(indexed_stem[1])) if word.startswith(stem))


def _ordinal_values(text: str) -> list[int]:
    """'Tretji, četrti in peti' -> [3, 4, 5]; 'osmi do enajsti' -> [8, …, 11]."""
    numbers = [_ordinal_value(word) for word in re.findall(ORDINAL, text, re.I)]
    return list(range(numbers[0], numbers[1] + 1)) if " do " in text and len(numbers) == 2 else numbers


def _format_english_ordinal(number: int) -> str:
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10 if number not in (11, 12, 13) else 0, 'th')}"


class _Article:
    """An article being amended: its title and paragraphs, each remembering its number in the law in force, as the
    bill names paragraphs by the numbers they had before the change ("dosedanji sedmi odstavek")."""

    def __init__(self, article: dict[str, Any]) -> None:
        self.title: str = article["title"]
        self.paras: list[dict[str, Any]] = []
        for paragraph in article["paras"]:
            match = NUMBERED.match(paragraph)
            self.paras.append({"old": int(match[1]) if match else None, "numbered": bool(match), "text": paragraph[match.end():] if match else paragraph})

    def index(self, old_number: int) -> int:
        position = next((position for position, paragraph in enumerate(self.paras) if paragraph["old"] == old_number), None)
        if position is None:
            raise Unparsed(f"no {_format_english_ordinal(old_number)} paragraph in the consolidated text")
        return position

    def new_number(self, old_number: int) -> int | None:
        """The number the old n-th paragraph has now, or None if it was struck out."""
        current_number = 0
        for paragraph in self.paras:
            current_number += paragraph["numbered"]
            if paragraph["old"] == old_number:
                return current_number
        return None

    def rendered(self) -> tuple[str, list[str]]:
        lines, current_number = [], 0
        for paragraph in self.paras:
            current_number += paragraph["numbered"]
            lines.append(f"({current_number}) {paragraph['text']}" if paragraph["numbered"] else paragraph["text"])
        return self.title, lines


def _replace_text(text: str, old_text: str, new_text: str, where: str) -> str:
    old_text = one_line(old_text)
    occurrences = text.count(old_text)
    if occurrences == 0:
        raise Unparsed(f"»{old_text}« is not in the {where}")
    if occurrences > 1:
        raise Unparsed(f"»{old_text}« stands {occurrences} times in the {where}")
    text = text.replace(old_text, one_line(new_text), 1)
    return re.sub(r" +([,.;:])", r"\1", re.sub(r"  +", " ", text)).strip()


def _new_paras(text: str) -> list[dict[str, Any]]:
    return [{"old": None, "numbered": bool(NUMBERED.match(paragraph)), "text": NUMBERED.sub("", paragraph)} for paragraph in _split_numbered_paragraphs(text)]


def _edit_article(article: _Article, scope: Any, old_text: str, new_text: str) -> None:
    if scope == "title":
        article.title = "(" + _replace_text(article.title.strip("()"), old_text, new_text, "title") + ")"
        return
    paragraph_index = scope
    if paragraph_index is None:
        if len(article.paras) != 1:
            raise Unparsed(f"no paragraph named for »{one_line(old_text)}«")
        paragraph_index = 0
    where = f"{_format_english_ordinal(article.paras[paragraph_index]['old'])} paragraph" if article.paras[paragraph_index]["old"] else "article"
    article.paras[paragraph_index]["text"] = _replace_text(article.paras[paragraph_index]["text"], old_text, new_text, where)


def apply_amendment(body: str, law: dict[str, Any]) -> dict[str, Any]:
    """{law article: (before, after)} for one amending article; before/after are (title, paragraphs) or None.
    `law` is law_articles() of the consolidated text. Raises Unparsed on a phrasing it doesn't read, or on a change
    it can't place exactly."""
    text, quotes = quoted(strip_act_citation(body))
    sentences = [sentence.strip() for sentence in re.split(r"(?<=[.⟧])\s+(?=[A-ZČŠŽ0-9])", text) if sentence.strip()]
    changes: dict[str, Any] = {}
    edited: dict[str, _Article] = {}  # law article -> _Article being edited by "V N. členu …" sentences
    renumberings: dict[str, Any] = {}  # law article -> [(old paragraph number, the new number the bill gives it)]
    target: str | None = None  # the law article the current sentence edits: the last one a "V N. členu" named

    def law_article(article_number: str) -> Any:
        if article_number not in law:
            raise Unparsed(f"{article_number} člen is not in the consolidated text")
        return law[article_number]

    def quoted_text(quote_index: str) -> str:
        return quotes[int(quote_index)]

    for sentence in sentences:
        sentence = sentence.rstrip(".").strip()
        if re.fullmatch(r"\d+", sentence) or sentence == sentence.upper():
            continue  # a section heading run into the article's last paragraph
        match = re.match(rf"^(?:se )?({ARTICLE_NUM}) člen (?:se )?spremeni tako, da se glasi:? ⟦(\d+)⟧$", sentence, re.I)
        if match:
            law_entry = law_article(match[1])
            changes[match[1]] = ((law_entry["title"], law_entry["paras"]), _new_article(quoted_text(match[2])))
            continue
        match = re.match(rf"^(?:se )?({ARTICLE_NUM}) člen (?:se )?črta$", sentence, re.I)
        if match:
            law_entry = law_article(match[1])
            changes[match[1]] = ((law_entry["title"], law_entry["paras"]), None)
            continue
        match = re.match(rf"^(?:se )?za ({ARTICLE_NUM}) členom (?:se )?doda nov ({ARTICLE_NUM}) člen, ki se glasi:? ⟦(\d+)⟧$",
                     sentence, re.I)
        if match:
            changes[match[2]] = (None, _new_article(quoted_text(match[3])))
            continue
        # an instruction inside an article: first where (article, paragraph, title), then what
        match = re.match(rf"^(?:se )?v ({ARTICLE_NUM}) členu,? ", sentence, re.I)
        if match:
            target, sentence = match[1], sentence[match.end():]
        if target is None:
            raise Unparsed(f"phrasing not handled: {sentence[:100]}")
        if target not in edited:
            edited[target] = _Article(law_article(target))
        article_in_edit = edited[target]
        scope: int | str | None = None
        match = re.match(rf"^(?:se )?v (?:dosedanj\w+ )?({ORDINAL}) odstavku(?:, ki postane ({ORDINAL}) odstavek,)? ", sentence, re.I)
        if match:
            scope, sentence = article_in_edit.index(_ordinal_value(match[1])), sentence[match.end():]
            if match[2]:
                renumberings.setdefault(target, []).append((_ordinal_value(match[1]), _ordinal_value(match[2])))
        elif match := re.match(r"^(?:se )?v besedilu člena, ki se označi kot prvi odstavek,? ", sentence, re.I):
            if len(article_in_edit.paras) != 1 or article_in_edit.paras[0]["numbered"]:
                raise Unparsed("the article is not one unnumbered paragraph")
            article_in_edit.paras[0].update(numbered=True, old=1)
            scope, sentence = 0, sentence[match.end():]
        elif match := re.match(r"^(?:se )?v naslovu člena ", sentence, re.I):
            scope, sentence = "title", sentence[match.end():]
        sentence = re.sub(r"^se ", "", sentence)

        match = re.match(rf"^(?:črta(?:ta|jo)? {QUOTED_NOUN} ⟦(\d+)⟧|{QUOTED_NOUN} ⟦(\d+)⟧ (?:se )?črta(?:ta|jo)?)$", sentence, re.I)
        if match:
            _edit_article(article_in_edit, scope, quoted_text(match[1] or match[2]), "")
            continue
        match = re.match(rf"^{QUOTED_NOUN} ⟦(\d+)⟧ (?:se )?nadomesti(?:ta|jo)? (?:z|s) {QUOTED_NOUN_WITH} ⟦(\d+)⟧$", sentence, re.I)
        if match:
            _edit_article(article_in_edit, scope, quoted_text(match[1]), quoted_text(match[2]))
            continue
        if scope is not None:
            raise Unparsed(f"phrasing not handled: {sentence[:100]}")
        match = re.match(rf"^({ORDINAL_LIST}) odstav\w+ (?:se )?črta(?:ta|jo)?$", sentence, re.I)
        if match:
            gone = {article_in_edit.index(old_number) for old_number in _ordinal_values(match[1])}
            article_in_edit.paras = [paragraph for paragraph_index, paragraph in enumerate(article_in_edit.paras) if paragraph_index not in gone]
            continue
        match = re.match(rf"^({ORDINAL}) odstavek (?:se )?spremeni tako, da se glasi:? ⟦(\d+)⟧$", sentence, re.I)
        if match:
            paragraph_index, new_paragraphs = article_in_edit.index(_ordinal_value(match[1])), _new_paras(quoted_text(match[2]))
            if len(new_paragraphs) != 1:
                raise Unparsed("one paragraph replaced by several")
            article_in_edit.paras[paragraph_index]["text"] = new_paragraphs[0]["text"]
            continue
        match = re.match(rf"^za ({ORDINAL}) odstavkom (?:se )?doda(?:ta|jo)? nov\w* ({ORDINAL_LIST}) odstav\w+, ki se "
                     rf"glas\w+:? ⟦(\d+)⟧$", sentence, re.I)
        if match:
            paragraph_index = article_in_edit.index(_ordinal_value(match[1]))
            article_in_edit.paras[paragraph_index + 1:paragraph_index + 1] = _new_paras(quoted_text(match[3]))
            continue
        match = re.match(rf"^dosedanj\w+ ({ORDINAL_LIST}) odstav\w+ postane(?:ta|jo)? ({ORDINAL_LIST}) odstav\w+$", sentence, re.I)
        if match:
            olds, news = _ordinal_values(match[1]), _ordinal_values(match[2])
            if len(olds) != len(news):
                raise Unparsed(f"can't read the renumbering: {sentence[:80]}")
            renumberings.setdefault(target, []).extend(zip(olds, news, strict=True))
            continue
        raise Unparsed(f"phrasing not handled: {sentence[:100]}")
    for article_number, article_in_edit in edited.items():
        for old_number, wanted_number in renumberings.get(article_number, []):  # the bill states the new numbers: they must agree with the edits
            actual_number = article_in_edit.new_number(old_number)
            if actual_number != wanted_number:
                raise Unparsed(f"the bill makes the old {_format_english_ordinal(old_number)} paragraph the {_format_english_ordinal(wanted_number)}, lawdiff "
                               f"{'the ' + _format_english_ordinal(actual_number) if actual_number else 'struck it out'}")
        law_entry = law[article_number]
        changes[article_number] = ((law_entry["title"], law_entry["paras"]), article_in_edit.rendered())
    return changes
