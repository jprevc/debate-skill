#!/usr/bin/env python3
"""Fetch, search, quote and verify debate sources without loading whole pages into context.

Subcommands (run with -h for options):
  fetch  <folder> <url> [keyword ...]   download page/PDF -> cached text in evidence/files/web/, print keyword hits
                                        (--render: load it in headless Chromium first, for JavaScript sites;
                                         --archive: the latest Wayback Machine snapshot, for a site that is down)
  pxweb  search|meta|fetch ...          statistical tables via the PxWeb API (SiStat by default)
  papers <words ...> | <DOI>            research papers via OpenAlex: search, or one paper's type, retraction,
                                        funders and open copies (OPENALEX_API_KEY optional)
  data   <folder> <script.py>           run a pinned statistics script (sistat, wbgapi, sdmx1 …) with uv and
                                        cache its rows as text in evidence/files/data/; verify --live re-runs it
  import <folder> <file> --name <slug>  text of a file the user supplied (in sources/) -> evidence/files/user-<slug>.txt;
                                        the original is never changed, and its path becomes the Evidence url
  sources <folder> [keyword ...]        list sources already cached in evidence/files/, matching the keywords
  search <file> <keyword ...>           keyword hits in a cached text file (also works on any local .txt/.pdf)
  show   <file> <A-B>                   print paragraphs A..B (max 40) of a cached text file
  quote  <folder> <file> <A-B> --id ... write an Evidence file whose Quote/Context are copied from the cached file
                                        (with EVIDENCE_ARCHIVE=1, a web page is snapshot by Save Page Now: archive_url)
  archive <folder>                      snapshot the quoted web pages that have no archive_url yet (EVIDENCE_ARCHIVE=1)
  calc   <folder> "<formula>" --id ...  write an Evidence file that computes a number from numbers in other Evidence
                                        (--at ID:VALUE=WORDS picks the passage of a number that stands in several),
                                        e.g. "E-CON-001:1195 / E-PRO-004:63900 * 100"; verify recomputes it
  numbers <folder> <case file> [...]    advisory: numbers in each Claim and response that none of its Evidence states
                                        (the header's Evidence plus IDs in the body); NUMBER <file>:<line>: ... lines
  lawdiff <folder> <bill> <law>         line up a Slovenian bill's amending articles with the consolidated law (PIS):
                                        each article in force and as amended -> evidence/files/lawdiff/<law>-<bill>.txt
                                        (an article it can't apply is marked unparsed and shown as both full texts)
  verify <folder> [ID ...] [--live]     check each Evidence quote against its cached source and/or the live URL,
                                        and recompute each calc
                                        (live: exact | partial | missing | unreachable, or unchanged when the
                                        download is byte-identical to the cached one; when a site is down (not
                                        404/410, not --render), archived <date>: exact | partial | missing
                                        against its Wayback Machine snapshot)

Cached text files have one paragraph per line, so "line" = "paragraph" everywhere.
<folder> is the debate's agent/ folder; a project folder that contains agent/ is accepted too.
"""
import argparse
import ast
import datetime
import decimal
import hashlib
import html
import html.parser
import http.client
import json
import operator
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

# Any: JSON read from disk or an API (cache metadata, PxWeb, OpenAlex); its keys vary by source kind.
Meta = dict[str, Any]
Quality = Literal["exact", "partial", "missing"]

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_BYTES = 40_000_000
SHOW_MAX_LINES = 40
SHOW_MAX_CHARS = 14_000


# ---------- download & convert ----------

def _read_response_body(response: http.client.HTTPResponse) -> bytes:
    """The response body, decompressed: some servers (the Wayback Machine's id_ replies among them) send gzip
    or deflate although the request asks for no encoding. Brotli would need a library and is left as it is."""
    raw = response.read(MAX_BYTES)
    content_encoding = (response.headers.get("Content-Encoding") or "").strip().lower()
    if content_encoding in ("gzip", "x-gzip"):
        return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
    if content_encoding == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:  # raw deflate, without the zlib header
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def _download(url: str) -> tuple[bytes, str, bool]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return _read_response_body(response), response.headers.get("Content-Type", ""), False
    except urllib.error.URLError as error:
        if "CERTIFICATE" not in str(error).upper():
            raise
    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(request, timeout=40, context=ssl_context) as response:
        return _read_response_body(response), response.headers.get("Content-Type", ""), True


class _TextExtractor(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
             "section", "article", "blockquote", "pre", "header", "footer", "nav", "aside", "main",
             "figure", "figcaption", "dd", "dt", "hr", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text_parts: list[str] = []
        self.skip, self.title, self._in_title = 0, "", False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title" and not self.title:
            self._in_title = True
        elif tag in self.BLOCK:
            self.text_parts.append("\n")
        elif tag == "td" or tag == "th":
            self.text_parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.text_parts.append(data)


def _decode_text(raw: bytes, content_type: str) -> str:
    charset_match = re.search(r"charset=([\w-]+)", content_type, re.I) or re.search(rb'charset=["\']?([\w-]+)', raw[:4000], re.I)
    tried: list[str] = []
    if charset_match:
        charset = charset_match.group(1)
        tried.append(charset.decode() if isinstance(charset, bytes) else charset)
    for charset in tried + ["utf-8", "cp1250"]:
        try:
            return raw.decode(charset)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1")


def _clean_paragraphs(lines: Iterable[str]) -> list[str]:
    """Collapse whitespace, one paragraph per line, drop empties and consecutive duplicates."""
    paragraphs: list[str] = []
    for line in lines:
        line = re.sub(r"\s+", " ", line.replace("­", "")).strip()
        if line and (not paragraphs or paragraphs[-1] != line):
            paragraphs.append(line)
    return paragraphs


def _pdf_to_paragraphs(pdf_path: Path | str) -> list[str]:
    text = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf_path), "-"],
                         capture_output=True, text=True, check=True).stdout
    raw_lines = [line.strip() for line in text.replace("\f", "\n\n").splitlines()]
    lengths = sorted(len(line) for line in raw_lines if len(line) > 20)
    median = lengths[len(lengths) // 2] if lengths else 80
    paragraphs: list[str] = []
    current_paragraph: list[str] = []
    for line in raw_lines:
        if re.fullmatch(r"\d{1,4}|- ?\d{1,4} ?-|\d+ ?/ ?\d+", line):
            continue  # page numbers
        if not line:
            if current_paragraph:
                paragraphs.append(" ".join(current_paragraph))
                current_paragraph = []
            continue
        current_paragraph.append(line)
        # A visibly short line ends a paragraph (last line of a paragraph, or a heading).
        if len(line) < 0.8 * median:
            paragraphs.append(" ".join(current_paragraph))
            current_paragraph = []
    if current_paragraph:
        paragraphs.append(" ".join(current_paragraph))
    return _clean_paragraphs(paragraphs)


def to_paragraphs(raw: bytes, content_type: str, workdir: Path | str) -> tuple[list[str], str, str]:
    """Return (paragraphs, title, kind)."""
    if raw[:5] == b"%PDF-":
        temporary_pdf = Path(workdir) / "tmp.pdf"
        temporary_pdf.write_bytes(raw)
        try:
            return _pdf_to_paragraphs(temporary_pdf), "", "pdf"
        finally:
            temporary_pdf.unlink(missing_ok=True)
    text = _decode_text(raw, content_type)
    if "html" in content_type.lower() or re.search(r"<html|<body|<p[ >]", text[:5000], re.I):
        parser = _TextExtractor()
        parser.feed(text)
        return _clean_paragraphs("".join(parser.text_parts).split("\n")), html.unescape(parser.title).strip(), "html"
    return _clean_paragraphs(text.splitlines()), "", "text"


def cache_name(url: str) -> str:
    """Returns a file-name stem for a URL: a readable slug of the address plus a short hash, so each URL caches to its own file."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", re.sub(r"^https?://(www\.)?", "", url)).strip("-")[:60]
    return f"{slug}-{hashlib.sha1(url.encode()).hexdigest()[:8]}"


RENDER_SCRIPT = Path(__file__).with_name("render.py")
DOC_LINK = re.compile(r"\.(pdf|docx?|odt|rtf)(\?|#|$)|/api/|download|prenos|objava|dokument", re.I)


def _render_page(url: str) -> tuple[bytes, str, Meta]:
    """Rendered HTML via scripts/render.py (headless Chromium through `uv run --script`)."""
    completed_process = subprocess.run(["uv", "run", "--quiet", "--script", str(RENDER_SCRIPT), url],
                       capture_output=True, text=True, timeout=240)
    if completed_process.returncode != 0:
        raise RuntimeError(f"render failed: {(completed_process.stderr or completed_process.stdout).strip()[-400:]}")
    rendered = json.loads(completed_process.stdout)
    return rendered["html"].encode("utf-8"), "text/html; charset=utf-8", rendered


def fetch_to_cache(folder: Path | str, url: str, *, refresh: bool = False, render: bool = False,
                   archive: bool = False) -> tuple[Path, Meta]:
    """Downloads a URL into the debate's web cache and returns the cached text path and its metadata; a cached copy is reused unless `refresh` is set."""
    if render and archive:
        raise ValueError("--render and --archive don't combine: the archive keeps what the site served")
    web_cache_dir = Path(folder) / "evidence" / "files" / "web"
    web_cache_dir.mkdir(parents=True, exist_ok=True)
    base = web_cache_dir / (cache_name(url) + ("-rendered" if render else "-archived" if archive else ""))
    text_path, meta_path = base.with_suffix(".txt"), base.with_suffix(".json")
    if text_path.exists() and not refresh:
        return text_path, json.loads(meta_path.read_text(encoding="utf-8"))
    extra: Meta = {}
    if archive:
        snapshot = _latest_snapshot(url)
        if not snapshot:
            raise LookupError("the Wayback Machine has no snapshot of this URL")
        raw, content_type, insecure = _get_snapshot(snapshot)
        extra = {"archive_url": snapshot, "archived": _snapshot_date(snapshot)}
    elif render:
        raw, content_type, rendered = _render_page(url)
        insecure = False
        extra = {"rendered": True, "final_url": rendered["url"], "status": rendered["status"],
                 "links": list({href: [text, href] for text, href in rendered["links"] if href.startswith("http")}.values())[:600]}
    else:
        raw, content_type, insecure = _download(url)
    paragraphs, title, kind = to_paragraphs(raw, content_type, web_cache_dir)
    if kind == "pdf":
        base.with_suffix(".pdf").write_bytes(raw)
    text_path.write_text("\n".join(paragraphs) + "\n", encoding="utf-8")
    info = {"url": url, "fetched": datetime.date.today().isoformat(), "content_type": content_type, "kind": kind,
            "title": title, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "paragraphs": len(paragraphs), "tls_unverified": insecure, **extra}
    meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return text_path, info


# ---------- the Wayback Machine (archive.org) ----------

WAYBACK_API = "https://archive.org/wayback/available?url="
SNAPSHOT_RE = re.compile(r"^https?://web\.archive\.org/web/(\d{14})[a-z_]*/(.+)$")


def _snapshot_date(snapshot_url: str | None) -> str:
    match = SNAPSHOT_RE.match(snapshot_url or "")
    return f"{match[1][:4]}-{match[1][4:6]}-{match[1][6:8]}" if match else ""


def _latest_snapshot(url: str) -> str | None:
    """The URL of the latest Wayback Machine snapshot of url, or None."""
    raw, _, _ = _download(WAYBACK_API + urllib.parse.quote(url, safe=""))
    closest = (json.loads(raw).get("archived_snapshots") or {}).get("closest") or {}
    is_ordinary_capture = closest.get("available") and str(closest.get("status")) == "200"  # not a capture of an error or redirect
    return closest.get("url") if is_ordinary_capture and SNAPSHOT_RE.match(closest.get("url", "")) else None


def _get_snapshot(snapshot_url: str) -> tuple[bytes, str, bool]:
    """The archived bytes as the site served them (the id_ form leaves out the Wayback Machine's toolbar)."""
    match = SNAPSHOT_RE.match(snapshot_url)
    if not match:
        raise ValueError(f"not a Wayback Machine snapshot URL: {snapshot_url}")
    return _download(f"https://web.archive.org/web/{match[1]}id_/{match[2]}")


def _save_page_now(url: str) -> str:
    """Ask the Wayback Machine to snapshot url now (Save Page Now); the snapshot's URL, or an exception."""
    request = urllib.request.Request("https://web.archive.org/save/" + url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        for candidate_url in (response.geturl(), response.headers.get("Content-Location", ""), response.headers.get("Location", "")):
            candidate_url = urllib.parse.urljoin("https://web.archive.org/", candidate_url or "")
            if SNAPSHOT_RE.match(candidate_url):
                return candidate_url
    raise RuntimeError("Save Page Now gave no snapshot URL")


def _archiving_enabled() -> bool:
    """EVIDENCE_ARCHIVE turns on snapshots of quoted pages; off by default, since it sends each URL to archive.org."""
    return os.environ.get("EVIDENCE_ARCHIVE", "").strip().lower() not in ("", "0", "off", "false", "no")


def _known_snapshot(metadata: Mapping[str, Any]) -> str | None:
    return metadata.get("archive_url") or metadata.get("snapshot_url")


def _save_snapshot(meta_file: Path, metadata: Meta) -> str | None:
    """Save Page Now for a fetched web page, recorded in its cache metadata so each page is sent once."""
    fresh = json.loads(meta_file.read_text(encoding="utf-8"))  # another Advocate may have saved it meanwhile
    if not _known_snapshot(fresh):
        fresh["snapshot_url"] = _save_page_now(fresh["url"])
        temporary_file = meta_file.with_name(f".{meta_file.name}.{os.getpid()}")
        temporary_file.write_text(json.dumps(fresh, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temporary_file, meta_file)  # atomic: a parallel quote never reads half a file
    metadata.update(fresh)
    return _known_snapshot(fresh)


def _is_web_page(folder: Path | str, meta_file: Path | str, metadata: Mapping[str, Any]) -> bool:
    """A page `fetch` cached in evidence/files/web/ (not a pxweb query, a data script or a user's file)."""
    return (str(metadata.get("url", "")).startswith("http") and metadata.get("kind") in ("html", "pdf", "text")
            and not metadata.get("user_supplied") and not metadata.get("post_query")
            and Path(meta_file).resolve().is_relative_to((Path(folder) / "evidence" / "files" / "web").resolve()))


def load_lines(path: Path | str) -> tuple[Path, list[str]]:
    """Returns the path actually read and its paragraphs as a list of lines; a PDF is converted to a cached `.txt` first."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        cached = path.with_suffix(".txt")
        if "sources" in path.resolve().parts:  # never write into the user's sources/; import the file instead
            return path, _pdf_to_paragraphs(path)
        if not cached.exists():
            cached.write_text("\n".join(_pdf_to_paragraphs(path)) + "\n", encoding="utf-8")
        path = cached
    return path, path.read_text(encoding="utf-8", errors="replace").splitlines()


# ---------- matching ----------

_TYPOGRAPHY_TRANSLATION = str.maketrans({"„": '"', "“": '"', "”": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "‚": "'",
                        "–": "-", "—": "-", "‑": "-", " ": " ", "­": ""})


def normalize_text(text: str, *, fold_accents: bool = False) -> str:
    """Returns the text normalized for matching: Unicode-folded, case-folded, whitespace collapsed, and accents removed when `fold_accents` is set."""
    text = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHY_TRANSLATION).casefold()
    if fold_accents:
        text = "".join(character for character in unicodedata.normalize("NFD", text) if not unicodedata.combining(character))
    return re.sub(r"\s+", " ", text).strip()


def match_quality(quote: str, haystack_norm: str) -> Quality:
    """exact | partial | missing. Ellipses split the quote into segments checked separately."""
    segments = [normalize_text(part) for part in re.split(r"\[\s*(?:\.\.\.|…)\s*\]|…|\.\.\.", quote)]
    segments = [segment for segment in segments if len(segment) > 3]
    if not segments:
        return "missing"
    if all(segment in haystack_norm for segment in segments):
        return "exact"
    words = normalize_text(quote).split()
    shingle_size = 6
    if len(words) < shingle_size:
        return "missing"
    shingles = [" ".join(words[i:i + shingle_size]) for i in range(len(words) - shingle_size + 1)]
    shingle_hit_share = sum(1 for shingle in shingles if shingle in haystack_norm) / len(shingles)
    return "partial" if shingle_hit_share >= 0.6 else "missing"


# ---------- subcommands ----------

def print_hits(lines: Sequence[str], keywords: Sequence[str], max_hits: int) -> None:
    """Prints the paragraphs that contain each keyword (up to `max_hits` per keyword), or the first lines when there are no keywords."""
    if not keywords:
        for line_number, line in enumerate(lines[:15], 1):
            print(f"L{line_number}: {line[:200]}")
        return
    for keyword in keywords:
        normalized_keyword = normalize_text(keyword, fold_accents=True)
        hits = [line_number for line_number, line in enumerate(lines, 1) if normalized_keyword in normalize_text(line, fold_accents=True)]
        print(f"== '{keyword}': {len(hits)} paragraph(s)" + (f", first {max_hits} shown" if len(hits) > max_hits else ""))
        for line_number in hits[:max_hits]:
            line = lines[line_number - 1]
            match_position = normalize_text(line, fold_accents=True).find(normalized_keyword)
            start = max(0, match_position - 110)
            snippet = line[start:start + 260]
            print(f"L{line_number}: {'…' if start else ''}{snippet}{'…' if start + 260 < len(line) else ''}")


def cmd_fetch(args: argparse.Namespace) -> None:
    """Runs the `fetch` command: downloads a URL into the cache, then prints keyword hits; exits with status 1 and a hint if the download fails."""
    try:
        text_path, info = fetch_to_cache(args.folder, args.url, refresh=args.refresh, render=args.render, archive=args.archive)
    except Exception as error:  # noqa: BLE001 - report any failure as one line
        print(f"FAILED {args.url}: {type(error).__name__}: {error}")
        hint = "" if args.render or args.archive else \
            " If the site is down, retry with --archive. If the page needs JavaScript, retry with --render."
        print(f"→{hint} If this source matters, raise an Evidence Request (paywall/blocked) or try another URL.")
        sys.exit(1)
    relative_path = text_path.relative_to(Path(args.folder))
    status_notes = " (TLS certificate NOT verified)" if info.get("tls_unverified") else ""
    if info.get("archive_url"):
        status_notes += f" (archived {info['archived']}: {info['archive_url']})"
    print(f"cached: {relative_path}  [{info['kind']}, {info['paragraphs']} paragraphs, fetched {info['fetched']}]{status_notes}")
    if info.get("title"):
        print(f"title: {info['title']}")
    lines = text_path.read_text(encoding="utf-8").splitlines()
    if not args.render and not args.archive and info["kind"] == "html" and sum(map(len, lines)) < 1500:
        print("note: very little text; if the page needs JavaScript, retry with --render.")
    print_hits(lines, args.keywords, args.max)
    if info.get("links"):
        normalized_keywords = [normalize_text(normalized_keyword, fold_accents=True) for normalized_keyword in args.keywords]
        links = [link for link in info["links"]
                 if DOC_LINK.search(link[1]) or any(normalized_keyword in normalize_text(link[0] + " " + link[1], fold_accents=True) for normalized_keyword in normalized_keywords)]
        print(f"== document links and links matching the keywords ({len(links)}{', first 25 shown' if len(links) > 25 else ''}); fetch one to read it:")
        for text, href in links[:25]:
            print(f"  {text[:80] or '(no text)'} -> {href}")


def cmd_import(args: argparse.Namespace) -> None:
    """Runs the `import` command: copies a user-supplied file into the debate's evidence cache as a searchable text source."""
    source_path = Path(args.file).resolve()
    if not source_path.is_file():
        sys.exit(f"{args.file}: no such file")
    folder = Path(args.folder).resolve()
    files = folder / "evidence" / "files"
    files.mkdir(parents=True, exist_ok=True)
    name = "user-" + re.sub(r"[^a-zA-Z0-9]+", "-", re.sub(r"^user-", "", args.name)).strip("-")
    text_path, meta_path = files / f"{name}.txt", files / f"{name}.json"
    if text_path.exists() and not args.force:
        sys.exit(f"{text_path.relative_to(folder)} exists; pick another --name (or --force)")
    raw = source_path.read_bytes()
    paragraphs, title, kind = to_paragraphs(raw, "text/html" if source_path.suffix.lower() in (".html", ".htm") else "", files)
    text_path.write_text("\n".join(paragraphs) + "\n", encoding="utf-8")
    info = {"url": os.path.relpath(source_path, folder), "original": str(source_path), "fetched": datetime.date.today().isoformat(),
            "content_type": "", "kind": kind, "title": title, "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw), "paragraphs": len(paragraphs), "user_supplied": True}
    meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"imported: {text_path.relative_to(folder)}  [{kind}, {len(paragraphs)} paragraphs] from {info['url']}")
    if title:
        print(f"title: {title}")
    if sum(map(len, paragraphs)) < 1500:
        print("note: very little text; a scanned PDF needs OCR, a saved web page may need its live URL fetched with --render.")


def work_dir(folder: Path | str) -> Path:
    """The agent/ folder, given it or the project folder that holds it."""
    path = Path(folder)
    return path / "agent" if (path / "agent").is_dir() else path


def cmd_sources(args: argparse.Namespace) -> None:
    """Runs the `sources` command: lists the cached sources, with keyword hit counts when keywords are given."""
    files = Path(args.folder) / "evidence" / "files"
    normalized_keywords = [normalize_text(keyword, fold_accents=True) for keyword in args.keywords]
    matching_sources = []
    for text_path in sorted(files.rglob("*.txt")):
        meta_path = text_path.with_suffix(".json")
        info = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        label = " ".join([text_path.name, info.get("title", ""), info.get("url", "")])
        body = normalize_text(text_path.read_text(encoding="utf-8", errors="replace"), fold_accents=True) if normalized_keywords else ""
        hits = {keyword: body.count(keyword) for keyword in normalized_keywords}
        if normalized_keywords and not (any(keyword in normalize_text(label, fold_accents=True) for keyword in normalized_keywords) or any(hits.values())):
            continue
        matching_sources.append((text_path, info, hits))
    print(f"{len(matching_sources)} cached source(s){' matching ' + ', '.join(args.keywords) if normalized_keywords else ''}:")
    for text_path, info, hits in matching_sources:
        hit_summary = "  hits: " + ", ".join(f"{keyword}={count}" for keyword, count in hits.items()) if hits else ""
        print(f"- {text_path.relative_to(Path(args.folder))}  {info.get('title', '')[:90]}  <{info.get('url', 'local file')}>{hit_summary}")


# ---------- PxWeb statistical APIs (SiStat and other PxWeb databases) ----------

PXWEB_BASE = "https://pxweb.stat.si/SiStatData/api/v1/sl/Data"


def _pxweb_table_url(table: str, base: str) -> str:
    return table if table.startswith("http") else f"{base.rstrip('/')}/{table}"


def _pxweb_request(url: str, *, body: Mapping[str, Any] | None = None) -> tuple[bytes, str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
    for attempt in range(4):  # PxWeb servers rate-limit (typically ~30 calls / 10 s) and reset connections
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read(MAX_BYTES), response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt == 3:
                raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt == 3:
                raise
        import time
        time.sleep(3 * (attempt + 1))
    raise AssertionError("unreachable: the last attempt returns or raises")


def _pxweb_query(selections: Iterable[str]) -> list[dict[str, Any]]:
    """CODE=v1,v2 | CODE=top:N | CODE=* -> PxWeb query list."""
    query: list[dict[str, Any]] = []
    for selection in selections:
        code, _, values = selection.partition("=")
        if not values:
            sys.exit(f"bad selection '{selection}': use CODE=v1,v2 or CODE=top:N or CODE=*")
        filter_spec: dict[str, Any]
        if values == "*":
            filter_spec = {"filter": "all", "values": ["*"]}
        elif values.startswith("top:"):
            filter_spec = {"filter": "top", "values": [values[4:]]}
        else:
            filter_spec = {"filter": "item", "values": values.split(",")}
        query.append({"code": code, "selection": filter_spec})
    return query


def _pxweb_csv_to_paragraphs(raw: bytes, content_type: str) -> list[str]:
    """CSV -> one self-describing paragraph per row: 'COL: value | COL: value | …'."""
    import csv
    import io
    csv_rows = list(csv.reader(io.StringIO(_decode_text(raw, content_type))))
    if not csv_rows:
        return []
    header = csv_rows[0]
    return [" | ".join(header)] + [" | ".join(f"{column}: {value}" for column, value in zip(header, csv_row, strict=False)) for csv_row in csv_rows[1:]]


def pxweb_fetch_to_cache(folder: Path | str, url: str, query: list[dict[str, Any]],
                      *, refresh: bool = False) -> tuple[Path, Meta]:
    """Queries a PxWeb table and returns the cached CSV text path and its metadata; a cached copy is reused unless `refresh` is set."""
    body = {"query": query, "response": {"format": "csv"}}
    web_cache_dir = Path(folder) / "evidence" / "files" / "web"
    web_cache_dir.mkdir(parents=True, exist_ok=True)
    base = web_cache_dir / (cache_name(url + json.dumps(query, sort_keys=True)) + "-pxweb")
    text_path, meta_path = base.with_suffix(".txt"), base.with_suffix(".json")
    if text_path.exists() and not refresh:
        return text_path, json.loads(meta_path.read_text(encoding="utf-8"))
    title = json.loads(_pxweb_request(url)[0]).get("title", "")
    raw, content_type = _pxweb_request(url, body=body)
    paragraphs = _pxweb_csv_to_paragraphs(raw, content_type)
    text_path.write_text("\n".join(paragraphs) + "\n", encoding="utf-8")
    info = {"url": url, "fetched": datetime.date.today().isoformat(), "content_type": content_type, "kind": "pxweb",
            "title": title, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "paragraphs": len(paragraphs), "tls_unverified": False, "post_query": body}
    meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return text_path, info


def cmd_pxweb(args: argparse.Namespace) -> None:
    """Runs the `pxweb` command, and exits with status 1 and a hint when the server answers with an error or cannot be reached."""
    try:
        _run_pxweb_command(args)
    except urllib.error.HTTPError as error:
        print(f"FAILED: HTTP {error.code} {error.read()[:300].decode('utf-8', 'replace')}")
        print("→ Check the table id and codes with `pxweb meta`; every variable that can't be omitted needs a selection.")
        sys.exit(1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as error:
        print(f"FAILED: {type(error).__name__}: {error}. The server may be rate-limiting: wait a minute and retry.")
        sys.exit(1)


def _run_pxweb_command(args: argparse.Namespace) -> None:
    if args.action == "search":
        query_text = " ".join(args.args)
        tables = json.loads(_pxweb_request(f"{args.base}?query={urllib.parse.quote(query_text)}")[0])
        print(f"{len(tables)} table(s) for '{query_text}' (use a trailing * to match word stems, e.g. pokojnin*)"
              + (f", first {args.max} shown" if len(tables) > args.max else ""))
        for table in tables[:args.max]:
            print(f"- {table['id']}  {table['title']}  [published {table.get('published', '')[:10]}]")
    elif args.action == "meta":
        if not args.args:
            sys.exit("usage: pxweb meta <table> [CODE [keyword]]")
        table_metadata = json.loads(_pxweb_request(_pxweb_table_url(args.args[0], args.base))[0])
        if len(args.args) == 1:
            print(table_metadata.get("title", ""))
            for variable in table_metadata["variables"]:
                pairs = [f"{code}={value_text}" for code, value_text in zip(variable["values"], variable["valueTexts"], strict=False)]
                more = f" … (+{len(pairs) - 8}; list with: pxweb meta {args.args[0]} {variable['code']})" if len(pairs) > 8 else ""
                tags = "".join([" [time]" if variable.get("time") else "", " [can omit]" if variable.get("elimination") else ""])
                print(f"{variable['code']} — {variable['text']}{tags}: {'; '.join(pairs[:8])}{more}")
        else:
            variable = next((variable for variable in table_metadata["variables"] if variable["code"] == args.args[1]), None)
            if not variable:
                sys.exit(f"no variable {args.args[1]}")
            keyword = normalize_text(" ".join(args.args[2:]), fold_accents=True)
            for code, value_text in zip(variable["values"], variable["valueTexts"], strict=False):
                if keyword in normalize_text(value_text, fold_accents=True):
                    print(f"{code}={value_text}")
    else:  # fetch
        if not args.args:
            sys.exit("usage: pxweb fetch <table> CODE=v1,v2 … (with --folder)")
        if not args.folder:
            sys.exit("pxweb fetch needs --folder <debate folder>")
        url = _pxweb_table_url(args.args[0], args.base)
        text_path, info = pxweb_fetch_to_cache(args.folder, url, _pxweb_query(args.args[1:]), refresh=args.refresh)
        print(f"cached: {text_path.relative_to(Path(args.folder))}  [pxweb, {info['paragraphs'] - 1} rows]  {info['title']}")
        lines = text_path.read_text(encoding="utf-8").splitlines()
        for line_number, line in enumerate(lines[:args.max + 1], 1):
            print(f"L{line_number}: {line[:300]}")
        if len(lines) > args.max + 1:
            print(f"… {len(lines) - args.max - 1} more rows; read them with show, or narrow the selection.")


# ---------- research papers (OpenAlex) ----------

OPENALEX = "https://api.openalex.org"


REVIEW_WORDS = 'review OR meta-analysis OR "meta analysis" OR meta-regression OR survey OR synthesis'


class BudgetSpent(Exception):
    """OpenAlex's daily budget (the key's, or the network's shared one without a key) is used up."""


_budget: dict[str, str] = {}  # X-RateLimit-* headers of the last OpenAlex response


def _openalex(path: str, params: Mapping[str, str | int]) -> Meta:
    api_key = os.environ.get("OPENALEX_API_KEY")
    if api_key:
        params = {**params, "api_key": api_key}
    url = f"{OPENALEX}{path}?{urllib.parse.urlencode(params)}" if params else f"{OPENALEX}{path}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                _budget.update({header_name.lower(): header_value for header_name, header_value in response.headers.items() if header_name.lower().startswith("x-ratelimit-")})
                return json.loads(response.read(MAX_BYTES))
        except urllib.error.HTTPError as error:
            if error.code != 429:
                raise
            try:
                body = json.loads(error.read(MAX_BYTES))
            except ValueError:
                body = {}
            if body.get("reason") == "daily_budget" or body.get("error") == "not_enough_credits":
                raise BudgetSpent(error.headers.get("X-RateLimit-Reset")) from error
            if attempt == 3:  # a per-second limit: wait as told, then retry
                raise
            import time
            time.sleep(min(float(error.headers.get("Retry-After") or 1), 30))
    raise AssertionError("unreachable: the last attempt returns or raises")


def _describe_reset_time(seconds: str | int | None) -> str:
    if seconds is None:
        return "at midnight UTC"
    try:
        return f"in about {max(1, round(int(seconds) / 3600))} h"
    except (TypeError, ValueError):
        return "at midnight UTC"


def _budget_warning() -> None:
    """WARNING when less than a tenth of today's budget is left."""
    try:
        left, limit = int(_budget["x-ratelimit-remaining"]), int(_budget["x-ratelimit-limit"])
        per_search = int(_budget.get("x-ratelimit-credits-used") or 10) or 10
    except (KeyError, ValueError):
        return
    if left < limit / 10:
        whose = "this key's" if os.environ.get("OPENALEX_API_KEY") else "this network's shared"
        print(f"WARNING: OpenAlex budget low: {whose} budget has about {left // per_search} searches left today; "
              f"it resets {_describe_reset_time(_budget.get('x-ratelimit-reset'))}. Search only for what your Claims need.")


def _work_kind(work: Meta) -> str:
    """article | review | preprint | book … with the venue type, and RETRACTED when it is."""
    source = (work.get("primary_location") or {}).get("source") or {}
    kind = work.get("type", "?")
    if kind == "article" and source.get("type") == "repository":
        kind = "preprint"
    return kind + (" · RETRACTED" if work.get("is_retracted") else "")


def _paper_copies(work: Meta) -> list[tuple[str, str, str, str]]:
    seen: set[str] = set()
    copies: list[tuple[str, str, str, str]] = []
    for location in work.get("locations") or []:
        url = location.get("pdf_url") or location.get("landing_page_url")
        if not url or url in seen:
            continue
        seen.add(url)
        source = location.get("source") or {}
        copies.append((url, location.get("version") or "version unknown", source.get("type") or "?",
                    "open" if location.get("is_oa") else "closed"))
    return copies


def _paper_abstract(work: Meta) -> str:
    inverted_index = work.get("abstract_inverted_index") or {}
    positioned_words = sorted((position, word) for word, positions in inverted_index.items() for position in positions)
    return " ".join(word for _, word in positioned_words)


def cmd_papers(args: argparse.Namespace) -> None:
    """Runs the `papers` command: searches OpenAlex for papers, and prints a warning when the OpenAlex budget is spent."""
    try:
        _run_papers_command(args)
        _budget_warning()
    except BudgetSpent as error:
        if os.environ.get("OPENALEX_API_KEY"):
            print(f"WARNING: OpenAlex budget used up: this key's daily budget is spent; it resets {_describe_reset_time(str(error))}. "
                  "Until then, find papers with WebSearch and Google Scholar, and fetch them as usual.")
        else:
            print(f"WARNING: OpenAlex budget used up: the shared daily budget for this network is spent; it resets "
                  f"{_describe_reset_time(str(error))}. Until then, find papers with WebSearch and Google Scholar. A free key "
                  "(https://openalex.org/settings/api, set as OPENALEX_API_KEY) has its own, ten times larger budget.")
        sys.exit(1)
    except urllib.error.HTTPError as error:
        print(f"FAILED: HTTP {error.code} {error.read()[:300].decode('utf-8', 'replace')}")
        if error.code in (401, 403) and os.environ.get("OPENALEX_API_KEY"):
            print("WARNING: OpenAlex refused OPENALEX_API_KEY: check the key at https://openalex.org/settings/api.")
        sys.exit(1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as error:
        print(f"FAILED: {type(error).__name__}: {error}")
        sys.exit(1)


NO_API_KEY_WARNING = ("WARNING: OPENALEX_API_KEY is not set, so paper searches share one small free daily budget with everyone "
          "on this network, and can stop working mid-debate. A free key: https://openalex.org/settings/api; set it "
          "as OPENALEX_API_KEY (in Claude Code, under \"env\" in ~/.claude/settings.json) and start a new session.")


def _run_papers_command(args: argparse.Namespace) -> None:
    if not os.environ.get("OPENALEX_API_KEY"):
        print(NO_API_KEY_WARNING)
    if args.check:
        if os.environ.get("OPENALEX_API_KEY"):
            rate_limit = _openalex("/rate-limit", {})["rate_limit"]  # free: costs no budget
            left, total = rate_limit["daily_remaining_usd"], rate_limit["daily_budget_usd"]
            print(f"OPENALEX_API_KEY is set: {left / total:.0%} of today's budget left, "
                  f"about {round(left / 0.001)} searches; it resets {_describe_reset_time(rate_limit.get('resets_in_seconds'))}.")
            if left < total / 10:
                print("WARNING: OpenAlex budget low: fewer than a tenth of today's searches are left.")
        return
    if not args.words:
        sys.exit("usage: papers <words …> | <DOI>   (or --check)")
    query_text = " ".join(args.words).strip()
    identifier_match = re.match(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\S+)$", query_text, re.I) or re.match(r"^(W\d+)$", query_text)
    if identifier_match:
        ident = identifier_match.group(1)
        work = _openalex(f"/works/{'doi:' + ident if ident.startswith('10.') else ident}", {})
        venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name", "no venue")
        authors = [author["author"]["display_name"] for author in work.get("authorships", [])]
        print(f"{work['display_name']}\n{work.get('publication_date', work.get('publication_year'))} · {_work_kind(work)} · {venue}"
              f" · cited {work.get('cited_by_count', 0)} · {work.get('doi') or work['id']}")
        print("authors: " + (", ".join(authors[:8]) + (f" … (+{len(authors) - 8})" if len(authors) > 8 else "") or "unknown"))
        funders = [funder.get("display_name", "") for funder in work.get("funders") or []]
        print("funders: " + (", ".join(funders) if funders else "none recorded (read the paper's acknowledgements)"))
        print("copies (fetch the published version where you can):")
        for url, version, source_type, access in _paper_copies(work) or [("none listed", "", "", "")]:
            print(f"  - {url}  [{version}, {source_type}, {access}]")
        abstract = _paper_abstract(work)
        print("abstract: " + (abstract[:1500] + (" …" if len(abstract) > 1500 else "") if abstract else "none in OpenAlex"))
        return
    filters = []
    if args.since:
        filters.append(f"publication_year:>{args.since - 1}")
    if args.reviews:  # by title, not type:review: economics reviews are typed "article", and type:review is mostly medicine
        filters += [f"title.search:({REVIEW_WORDS})", "type:!dataset", "type:!book-review"]
    if args.open:
        filters.append("is_oa:true")
    params = {"search": query_text, "per-page": args.max,
              "select": "id,doi,display_name,publication_year,type,cited_by_count,is_retracted,"
                        "primary_location,locations"}
    if filters:
        params["filter"] = ",".join(filters)
    response = _openalex("/works", params)
    print(f"{response['meta']['count']} work(s) for '{query_text}', {len(response['results'])} shown")
    for work in response["results"]:
        venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name", "no venue")
        doi = (work.get("doi") or "").replace("https://doi.org/", "") or work["id"].rsplit("/", 1)[-1]
        open_copies = [f"{copy_url} [{version}]" for copy_url, version, _, access in _paper_copies(work) if access == "open"]
        print(f"- {work.get('publication_year')} · {_work_kind(work)} · cited {work.get('cited_by_count', 0)} · {venue} · {doi}\n"
              f"  {work['display_name']}\n  open copy: {open_copies[0] if open_copies else 'none listed'}")


# ---------- data scripts (statistics through a Python library: sistat, wbgapi, sdmx1, …) ----------

_SCRIPT_BLOCK = re.compile(r"^# /// script$(.*?)^# ///$", re.S | re.M)


def _script_dependencies(text: str) -> list[str] | None:
    block = _SCRIPT_BLOCK.search(text)
    if not block:
        return None
    body = "\n".join(line[2:] if line.startswith("# ") else line.lstrip("#") for line in block.group(1).splitlines())
    match = re.search(r"dependencies\s*=\s*\[(.*?)\]", body, re.S)
    return re.findall(r"[\"']([^\"']+)[\"']", match.group(1)) if match else []


def _run_data_script(script: Path | str) -> tuple[Meta, str]:
    """Run a PEP 723 script with uv; its last stdout line is {"title", "url", "rows": [{col: value}, …]}."""
    completed_process = subprocess.run(["uv", "run", "--quiet", "--script", str(script)], capture_output=True, text=True, timeout=900)
    if completed_process.returncode != 0:
        raise RuntimeError(f"script failed: {(completed_process.stderr or completed_process.stdout).strip()[-600:]}")
    last = next((line for line in reversed(completed_process.stdout.splitlines()) if line.strip()), "")
    try:
        output = json.loads(last)
    except json.JSONDecodeError as error:
        raise RuntimeError("the script's last line of output is not JSON: end it with "
                           "print(json.dumps({'title': …, 'url': …, 'rows': rows}, ensure_ascii=False))") from error
    rows = output.get("rows") if isinstance(output, dict) else None
    if not rows or not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("the JSON needs 'rows': a non-empty list of objects, one per data row")
    if not str(output.get("url", "")).startswith("http"):
        raise RuntimeError("the JSON needs 'url': the dataset's public page or API query URL (http…)")
    return output, last


def _data_cell(value: Any) -> str:  # Any: a cell of a data script's JSON row
    if value is None or (isinstance(value, float) and value != value):
        return ""
    return format(value, "g") if isinstance(value, float) and value.is_integer() and abs(value) < 1e15 else str(value)


def _data_rows(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Records -> header line + one self-describing paragraph per row, as pxweb fetch writes them."""
    head = list(dict.fromkeys(column for row in rows for column in row))
    return [" | ".join(head)] + [" | ".join(f"{column}: {_data_cell(row.get(column))}" for column in head) for row in rows]


def cmd_data(args: argparse.Namespace) -> None:
    """Runs the `data` command: runs a user's dependency-pinned data script and caches its output as a source."""
    folder, script = Path(args.folder), Path(args.script).resolve()
    if not script.exists():
        sys.exit(f"no script {args.script}")
    text = script.read_text(encoding="utf-8")
    deps = _script_dependencies(text)
    if deps is None:
        sys.exit("the script needs a `# /// script` block listing its dependencies (see reference/statistics.md)")
    loose = [dependency for dependency in deps if "==" not in dependency]
    if loose:
        sys.exit(f"pin every dependency to an exact version, so the Audit re-runs the same code: {', '.join(loose)}")
    dest = folder / "evidence" / "files" / "data"
    dest.mkdir(parents=True, exist_ok=True)
    kept = dest / script.name
    if kept.resolve() != script:
        if kept.exists() and kept.read_text(encoding="utf-8") != text:
            sys.exit(f"{kept.relative_to(folder)} exists with other code: rename your script")
        kept.write_text(text, encoding="utf-8")
    text_path, meta_path = kept.with_suffix(".txt"), kept.with_suffix(".json")
    if text_path.exists() and meta_path.exists() and not args.refresh and \
            json.loads(meta_path.read_text(encoding="utf-8")).get("script_sha256") == hashlib.sha256(text.encode()).hexdigest():
        info = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        try:
            output, raw = _run_data_script(kept)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            print(f"FAILED: {error}")
            sys.exit(1)
        paragraphs = _data_rows(output["rows"])
        text_path.write_text("\n".join(paragraphs) + "\n", encoding="utf-8")
        info = {"url": output["url"], "fetched": datetime.date.today().isoformat(), "content_type": "application/json",
                "kind": "data", "title": output.get("title", ""), "script": str(kept.relative_to(folder)),
                "script_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "sha256": hashlib.sha256(raw.encode()).hexdigest(), "bytes": len(raw.encode()),
                "paragraphs": len(paragraphs), "tls_unverified": False}
        meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"cached: {text_path.relative_to(folder)}  [data, {info['paragraphs'] - 1} rows]  {info['title']}  <{info['url']}>")
    lines = text_path.read_text(encoding="utf-8").splitlines()
    for line_number, line in enumerate(lines[:args.max + 1], 1):
        print(f"L{line_number}: {line[:300]}")
    if len(lines) > args.max + 1:
        print(f"… {len(lines) - args.max - 1} more rows; read them with show, or narrow the selection.")


def cmd_search(args: argparse.Namespace) -> None:
    """Runs the `search` command: prints the paragraphs of a cached source that contain the keywords."""
    _, lines = load_lines(args.file)
    print_hits(lines, args.keywords, args.max)


def parse_range(range_text: str, paragraph_count: int) -> tuple[int, int]:
    """Returns the first and last paragraph numbers of an `A-B` (or single number) range within `n` paragraphs; exits when it is malformed or out of bounds."""
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", range_text)
    if not match:
        sys.exit(f"bad range {range_text!r}; use A-B")
    first, last = int(match.group(1)), int(match.group(2) or match.group(1))
    if not (1 <= first <= last <= paragraph_count):
        sys.exit(f"range {range_text} outside 1-{paragraph_count}")
    return first, last


def cmd_show(args: argparse.Namespace) -> None:
    """Runs the `show` command: prints a range of paragraphs from a cached source, capped at `SHOW_MAX_LINES`."""
    _, lines = load_lines(args.file)
    first, last = parse_range(args.range, len(lines))
    if last - first + 1 > SHOW_MAX_LINES:
        last = first + SHOW_MAX_LINES - 1
        print(f"(capped at {SHOW_MAX_LINES} paragraphs: {first}-{last})")
    total = 0
    for line_number in range(first, last + 1):
        line_text = f"L{line_number}: {lines[line_number - 1]}"
        total += len(line_text)
        if total > SHOW_MAX_CHARS:
            print(f"(stopped at L{line_number - 1}: output cap reached; show a narrower range)")
            break
        print(line_text)


def _trim_paragraph(text: str, *, start_at: str | None = None, end_after: str | None = None) -> str:
    if start_at:
        position = text.find(start_at)
        if position < 0:
            sys.exit(f"--from text not found in first paragraph of the range: {start_at!r}")
        text = text[position:]
    if end_after:
        position = text.rfind(end_after)
        if position < 0:
            sys.exit(f"--to text not found in last paragraph of the range: {end_after!r}")
        text = text[:position + len(end_after)]
    return text


def cmd_quote(args: argparse.Namespace) -> None:
    """Runs the `quote` command: writes an Evidence file quoting a range of paragraphs from a cached source."""
    folder = Path(args.folder)
    path, lines = load_lines(args.file)
    first, last = parse_range(args.range, len(lines))
    evidence_path = folder / "evidence" / f"{args.id}.md"
    if evidence_path.exists() and not args.force:
        sys.exit(f"{evidence_path} exists; pick the next free ID (or --force to overwrite your own file)")
    quote_paragraphs = lines[first - 1:last]
    quote_paragraphs[0] = _trim_paragraph(quote_paragraphs[0], start_at=args.start_at)
    quote_paragraphs[-1] = _trim_paragraph(quote_paragraphs[-1], end_after=args.end_after)
    before = lines[max(0, first - 1 - args.context):first - 1]
    after = lines[last:last + args.context]
    meta_file = path.with_suffix(".json")
    metadata = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    relative_source = str(path.relative_to(folder)) if path.is_relative_to(folder) else str(path)
    url = args.url or metadata.get("url") or relative_source
    accessed = metadata.get("archived") or metadata.get("fetched") or datetime.date.today().isoformat()
    snapshot, queued = (_known_snapshot(metadata) if url == metadata.get("url") else None), None
    if not snapshot and url == metadata.get("url") and _archiving_enabled() and _is_web_page(folder, meta_file, metadata):
        try:
            snapshot = _save_snapshot(meta_file, metadata)
        except Exception as error:  # noqa: BLE001 - Save Page Now is rate-limited; the quote stands without it
            queued = f"{type(error).__name__}: {str(error)[:80]}"

    def blockquote(paragraphs: Sequence[str]) -> str:
        return "\n>\n".join(f"> {paragraph}" for paragraph in paragraphs) if paragraphs else "> (none: quote is at the edge of the source)"

    parts = [
        "---",
        f"id: {args.id}",
        f"added_by: {args.added_by}",
        f"stage: {args.stage}",
        f"url: {url}",
        f"accessed: {accessed}",
        f"title: {args.title}",
        f"author: {args.author}",
        f"publisher: {args.publisher}",
        f"published: {args.published}",
        f"language: {args.language}",
        f"source_file: {relative_source}",
        f"source_lines: {first}-{last}",
        *([f"archive_url: {snapshot}"] if snapshot else []),
        "---",
        "",
        "## Quote",
        "",
        blockquote(quote_paragraphs),
        "",
    ]
    if args.translation:
        parts += ["## Translation", "", f"> {args.translation}", ""]
    parts += [
        "## Context",
        "",
        "Before:",
        "",
        blockquote(before),
        "",
        "After:",
        "",
        blockquote(after),
        "",
        "## Audit",
        "",
        "- Quote found:",
        "- Supports:",
        "- Cherry-picked:",
        "- Source Tier:",
        "- Funder/affiliation:",
        "- Notes:",
        "",
    ]
    evidence_path.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote evidence/{args.id}.md ({len(' '.join(quote_paragraphs))} chars quoted from {relative_source} L{first}-{last})")
    if queued:
        print(f"note: no archive snapshot yet ({queued}); `evidence.py archive <folder>` retries it later.")


ARCHIVE_PAUSE = 6  # seconds between Save Page Now requests: anonymous use is limited to a few a minute


def cmd_archive(args: argparse.Namespace) -> None:
    """Snapshot every quoted web page that has none yet, and record it as archive_url in its Evidence."""
    if not _archiving_enabled():
        sys.exit("EVIDENCE_ARCHIVE is off: set EVIDENCE_ARCHIVE=1 to send quoted URLs to the Wayback Machine.")
    folder = Path(args.folder)
    waiting: dict[Path, list[Path]] = {}  # source metadata file -> Evidence files that quote it without a snapshot
    for evidence_file in sorted((folder / "evidence").glob("E-*.md")):
        front_matter = _read_front_matter(evidence_file.read_text(encoding="utf-8"))
        if front_matter.get("archive_url") or not front_matter.get("source_file"):
            continue
        meta_file = (folder / front_matter["source_file"]).with_suffix(".json")
        if meta_file.exists():
            metadata = json.loads(meta_file.read_text(encoding="utf-8"))
            if _is_web_page(folder, meta_file, metadata) and front_matter.get("url") == metadata["url"]:
                waiting.setdefault(meta_file, []).append(evidence_file)
    saved = failed = 0
    for index, (meta_file, evidence_files) in enumerate(waiting.items()):
        metadata = json.loads(meta_file.read_text(encoding="utf-8"))
        snapshot = _known_snapshot(metadata)
        if not snapshot:
            if index:
                time.sleep(ARCHIVE_PAUSE)
            try:
                snapshot = _save_snapshot(meta_file, metadata)
            except Exception as error:  # noqa: BLE001
                failed += len(evidence_files)
                print(f"FAILED {metadata['url']}: {type(error).__name__}: {str(error)[:80]} ({', '.join(evidence_file.stem for evidence_file in evidence_files)})")
                if isinstance(error, urllib.error.HTTPError) and error.code == 429:
                    print("→ Save Page Now is rate-limiting: run archive again in a few minutes.")
                    break
                continue
        for evidence_file in evidence_files:
            text = evidence_file.read_text(encoding="utf-8")
            evidence_file.write_text(re.sub(r"\A(---\n.*?\n)(---\n)", lambda match: f"{match[1]}archive_url: {snapshot}\n{match[2]}",  # noqa: B023 - called at once, within this iteration
                                text, count=1, flags=re.S), encoding="utf-8")
            saved += 1
        print(f"{snapshot}  {', '.join(evidence_file.stem for evidence_file in evidence_files)}")
    left = sum(map(len, waiting.values())) - saved
    print(f"{saved} Evidence given a snapshot" + (f", {left} still waiting" if left else "") + ".")


# ---------- calc: arithmetic over Evidence ----------

OPERAND = r"(E-(?:PRIMARY|USER|PRO|CON)(?:-[A-Z])?-\d{3}):(\d+(?:\.\d+)?)"
CALC_OPERAND = re.compile(rf"\b{OPERAND}\b")
CALC_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
            ast.Pow: operator.pow}


def _evaluate_calc_node(node: ast.AST, expr: str, operands: Sequence[tuple[str, str]], constants: list[str]) -> decimal.Decimal:
    """The value of a calc formula's syntax tree; collects each constant's text into constants, or ValueError."""
    if isinstance(node, ast.BinOp) and type(node.op) in CALC_OPS:
        left, right = _evaluate_calc_node(node.left, expr, operands, constants), _evaluate_calc_node(node.right, expr, operands, constants)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("exponent above 100")
        try:
            return CALC_OPS[type(node.op)](left, right)
        except (ZeroDivisionError, decimal.InvalidOperation):
            raise ValueError("division by zero") from None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _evaluate_calc_node(node.operand, expr, operands, constants)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Name) and re.fullmatch(r"_v\d+", node.id):
        return decimal.Decimal(operands[int(node.id[2:])][1])
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        text = ast.get_source_segment(expr, node)
        assert text is not None  # a parsed node has a position
        constants.append(text)
        return decimal.Decimal(text)
    raise ValueError(f"only numbers, Evidence operands (E-PRO-003:1234.5), + - * / ** and brackets are allowed, "
                     f"not {ast.get_source_segment(expr, node) or type(node).__name__}")


def _calc_result(formula: str) -> tuple[decimal.Decimal, list[tuple[str, str]], list[str], str]:
    """(result, [(id, value text)], [constant text], shown formula) of a calc formula, or ValueError.

    An operand is <Evidence ID>:<number as a plain decimal>; any other number is a constant."""
    operands: list[tuple[str, str]] = []

    def placeholder(match: re.Match[str]) -> str:
        operands.append((match[1], match[2]))
        return f"_v{len(operands) - 1}"
    expr = CALC_OPERAND.sub(placeholder, formula.replace("×", "*").replace("÷", "/").replace("−", "-"))
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as error:
        raise ValueError(f"not a formula: {error.msg}") from None
    constants: list[str] = []

    with decimal.localcontext() as context:
        context.prec = 28
        result = _evaluate_calc_node(tree.body, expr, operands, constants)
    if not operands:
        raise ValueError("the formula uses no Evidence: write each input as <Evidence ID>:<number>")
    shown = re.sub(r"_v(\d+)", lambda match: operands[int(match[1])][1], expr)
    return result, operands, constants, shown


def _format_calc_result(value: decimal.Decimal) -> str:
    """A result to 6 significant digits, never fewer than its whole part."""
    quantized = value.quantize(decimal.Decimal(1).scaleb(min(0, value.adjusted() - 5)), rounding=decimal.ROUND_HALF_UP)
    text = format(quantized, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


AT_WINDOW = 200  # how near an --at phrase must stand to its number, in characters either side


def _parse_at_phrases(specs: Iterable[str]) -> dict[tuple[str, str], list[str]]:
    """--at "E-ID:value=phrase" options (or the at: line of a calc) → {(id, value): [phrase, …]}. An input used
    twice for two passages with the same number gets one phrase for each."""
    phrases_by_operand: dict[tuple[str, str], list[str]] = {}
    for spec in specs:
        match = re.fullmatch(rf"\s*{OPERAND}\s*=\s*(.+?)\s*", spec)
        if not match or "|" in match[3]:
            raise ValueError(f"--at {spec!r}: write it as <Evidence ID>:<number>=<words next to the number>, without '|'")
        phrases_by_operand.setdefault((match[1], match[2]), []).append(match[3])
    return phrases_by_operand


def _calc_passages(text: str, value: decimal.Decimal, *, phrase: str | None = None) -> list[str]:
    """The passages of an Evidence file's text where the value stands, nearest to the phrase first (only those
    within AT_WINDOW)."""
    import numcheck
    hits = []
    words = re.compile(r"\s+".join(map(re.escape, phrase.split())), re.I) if phrase else None
    for name in ("Quote", "Context"):
        body = numcheck.read_blockquote_section(text, name)
        spots = [(match.start(), match.end()) for match in words.finditer(body)] if words else []
        for number in numcheck.find_numbers(body, quantities_only=False):
            if not any(abs(parsed_value) == value or abs(parsed_value) * number.scale == value for parsed_value, _ in number.values):
                continue
            # 0 when the phrase contains the number, else how far the number stands from the phrase
            distance = min((0 if phrase_start <= number.start < phrase_end else min(abs(phrase_start - number.start), abs(phrase_end - number.start)) for phrase_start, phrase_end in spots),
                       default=None) if words else 0
            if distance is None or distance > AT_WINDOW + len(phrase or ""):
                continue
            hits.append((distance, f"{name}: …{body[max(0, number.start - 70):number.start + len(number.text) + 50].strip()}…"))
    return [passage for _, passage in sorted(hits, key=lambda passage: passage[0])]


def _calc_inputs(folder: Path, operands: Sequence[tuple[str, str]],
                 *, phrases_by_operand: Mapping[tuple[str, str], list[str]] | None = None,
                 strict: bool = False) -> tuple[list[tuple[str, str, str]], list[str]]:
    """For each distinct operand, the passage of that Evidence's Quote or Context where its value stands, or a
    problem. phrases_by_operand maps (id, value) to words that stand next to the number, to pick its passage. With strict (when
    a calc is written), a value that stands in more than one passage needs those words."""
    phrases_by_operand = phrases_by_operand or {}
    found: list[tuple[str, str, str]] = []
    problems: list[str] = []
    for evidence_id, value_text in dict.fromkeys(operands):
        evidence_path = folder / "evidence" / f"{evidence_id}.md"
        if not evidence_path.exists():
            problems.append(f"{evidence_id} does not exist")
            continue
        text = evidence_path.read_text(encoding="utf-8")
        if re.search(r"^- Result:\s*failed", text, re.M | re.I):
            problems.append(f"{evidence_id} failed the Audit")
        value = decimal.Decimal(value_text)

        phrases = phrases_by_operand.get((evidence_id, value_text))
        if phrases:
            for phrase in phrases:
                hits = _calc_passages(text, value, phrase=phrase)
                if hits:
                    found.append((evidence_id, value_text, hits[0]))
                else:
                    problems.append(f"{value_text} is not in the Quote or Context of {evidence_id} near {phrase!r}")
            continue
        hits = _calc_passages(text, value)
        if not hits:
            problems.append(f"{value_text} is not in the Quote or Context of {evidence_id}")
        elif strict and len(hits) > 1:
            shown = "; ".join(hits[:3])
            problems.append(f"{value_text} stands in {len(hits)} places in {evidence_id} ({shown}{'; …' if len(hits) > 3 else ''}): "
                            f"pick its passage with --at \"{evidence_id}:{value_text}=<words next to it>\"")
        else:
            found.append((evidence_id, value_text, hits[0]))
    unused = [f"{evidence_id}:{value_text}" for evidence_id, value_text in phrases_by_operand if (evidence_id, value_text) not in operands]
    if unused:
        problems.append(f"--at names {', '.join(unused)}, which the formula does not use")
    return found, problems


def cmd_calc(args: argparse.Namespace) -> None:
    """Runs the `calc` command: writes an Evidence file holding a calculation from cited Evidence figures and its result."""
    folder = Path(args.folder)
    evidence_path = folder / "evidence" / f"{args.id}.md"
    if evidence_path.exists() and not args.force:
        sys.exit(f"{evidence_path} exists; pick the next free ID (or --force to overwrite your own file)")
    try:
        result, operands, constants, shown = _calc_result(args.formula)
    except ValueError as error:
        sys.exit(f"FAILED: {error}")
    try:
        phrases_by_operand = _parse_at_phrases(args.at)
    except ValueError as error:
        sys.exit(f"FAILED: {error}")
    found, problems = _calc_inputs(folder, operands, phrases_by_operand=phrases_by_operand, strict=True)
    if problems:
        sys.exit("FAILED: " + "; ".join(problems) + ". Copy each input from its Evidence as a plain decimal "
                 "(36,83 % → 36.83; 1.195 mio → 1195), or quote the Evidence that states it first.")
    formatted_result = _format_calc_result(result)
    today = datetime.date.today().isoformat()
    inputs = list(dict.fromkeys(evidence_id for evidence_id, _ in operands))
    parts = [
        "---", f"id: {args.id}", f"added_by: {args.added_by}", f"stage: {args.stage}", "kind: calc",
        f"url: evidence/{args.id}.md", f"accessed: {today}", f"title: {args.title}", f"author: {args.added_by}",
        "publisher: evidence.py calc", f"published: {today}", "language: n/a",
        f"formula: {args.formula}", f"inputs: {', '.join(inputs)}",
        *([f"at: {' | '.join(f'{evidence_id}:{value_text}={phrase}' for (evidence_id, value_text), phrases in phrases_by_operand.items() for phrase in phrases)}"] if phrases_by_operand else []),
        f"result: {formatted_result}", "---", "",
        "## Quote", "", f"> {shown} = {formatted_result}", "", "## Inputs", "",
        f"Method: {args.method}", "",
        *[f"- {value_text} from {evidence_id} ({passage})" for evidence_id, value_text, passage in found],
        *([f"- Constants: {', '.join(dict.fromkeys(constants))}"] if constants else []), "",
        "## Audit", "", "- Quote found:", "- Supports:", "- Cherry-picked:", "- Source Tier:",
        "- Funder/affiliation:", "- Notes:", "",
    ]
    evidence_path.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote evidence/{args.id}.md: {shown} = {formatted_result}")


def _calc_verify(folder: Path, front_matter: Mapping[str, str]) -> str:
    """recomputed | differs: … | input: … for a calc Evidence file."""
    try:
        result, operands, _, _ = _calc_result(front_matter.get("formula", ""))
    except ValueError as error:
        return f"formula: {error}"
    try:
        phrases_by_operand = _parse_at_phrases(front_matter["at"].split(" | ") if front_matter.get("at") else [])
    except ValueError as error:
        return f"at: {error}"
    _, problems = _calc_inputs(folder, operands, phrases_by_operand=phrases_by_operand)
    if problems:
        return "input: " + "; ".join(problems)
    formatted_result = _format_calc_result(result)
    return "recomputed" if formatted_result == front_matter.get("result") else f"differs: now {formatted_result}, file says {front_matter.get('result')}"


def _quote_section_text(text: str, name: str) -> str:
    match = re.search(rf"^## {name}\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not match:
        return ""
    return " ".join(line.lstrip(">").strip() for line in match.group(1).splitlines() if line.startswith(">"))


def _read_front_matter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    fields: dict[str, str] = {}
    for line in (match.group(1).splitlines() if match else []):
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = re.sub(r"\s+#\s.*$", "", value).strip()
    return fields


def _fetch_live_paragraphs(folder: Path, url: str, post_query: Meta | None, script_path: str | None,
                rendered: bool) -> tuple[list[str] | Exception, list[str], str | None]:
    """(paragraphs, notes, sha256 of the downloaded bytes) for the live source, or (the exception, [], None).

    The hash is given only for a plain download, the one case where the cache stores the same bytes."""
    try:
        with tempfile.TemporaryDirectory() as temporary_dir:
            if script_path:
                return _data_rows(_run_data_script(folder / script_path)[0]["rows"]), ["re-ran script"], None
            if post_query:
                raw, content_type = _pxweb_request(url, body=post_query)
                return _pxweb_csv_to_paragraphs(raw, content_type), ["re-queried"], None
            if rendered:
                raw, content_type, _ = _render_page(url)
                return to_paragraphs(raw, content_type, temporary_dir)[0], ["re-rendered"], None
            raw, content_type, insecure = _download(url)
            return (to_paragraphs(raw, content_type, temporary_dir)[0], ["TLS unverified"] if insecure else [],
                    hashlib.sha256(raw).hexdigest())
    except Exception as error:  # noqa: BLE001
        return error, [], None


def _is_site_down(error: Exception) -> bool:
    """The site failed to answer (connection, DNS, timeout, TLS, server error, blocked), as opposed to a page it
    says is gone (404, 410): an old snapshot must not vouch for a page its publisher removed."""
    return not (isinstance(error, urllib.error.HTTPError) and error.code in (404, 410))


def _fetch_archived_paragraphs(url: str, snapshot_url: str | None) -> tuple[list[str] | Exception, str | None]:
    """(paragraphs, snapshot URL) of the given snapshot, or else of the latest one, or (the exception, None)."""
    try:
        snapshot_url = snapshot_url or _latest_snapshot(url)
        if not snapshot_url:
            raise LookupError("no archived copy")
        raw, content_type, _ = _get_snapshot(snapshot_url)
        with tempfile.TemporaryDirectory() as temporary_dir:
            return to_paragraphs(raw, content_type, temporary_dir)[0], snapshot_url
    except Exception as error:  # noqa: BLE001
        return error, None


def cmd_verify(args: argparse.Namespace) -> None:
    """Runs the `verify` command: prints a table checking each Evidence quote against its cached copy and its live source."""
    folder = Path(args.folder)
    files = sorted((folder / "evidence").glob("E-*.md"))
    if args.ids:
        wanted_ids = set(args.ids)
        files = [evidence_file for evidence_file in files if evidence_file.stem in wanted_ids]
    print("| Evidence | cached copy | live source | note |\n|---|---|---|---|")
    sources: dict[tuple[str, str | None, str, bool], tuple[list[str] | Exception, list[str], str | None]] = {}
    archived: dict[tuple[str, str | None], tuple[list[str] | Exception, str | None]] = {}
    for evidence_file in files:
        text = evidence_file.read_text(encoding="utf-8")
        front_matter, quote = _read_front_matter(text), _quote_section_text(text, "Quote")
        if not quote:
            print(f"| {evidence_file.stem} | no quote | — | Quote section empty |")
            continue
        if front_matter.get("kind") == "calc":
            print(f"| {evidence_file.stem} | {_calc_verify(folder, front_matter)} | — | calc: {front_matter.get('formula', '')} |")
            continue
        url, notes = front_matter.get("url", ""), []
        cached = "—"
        source_file = front_matter.get("source_file")
        local = source_file or (url if url and not url.startswith("http") else "")
        if local:
            local_path = folder / local
            if local_path.exists():
                _, lines = load_lines(local_path)
                cached = match_quality(quote, normalize_text(" ".join(lines)))
            else:
                cached = "file missing"
        live = "—"
        if url.startswith("http") and (args.live or not local):
            rendered = source_file is not None and source_file.endswith("-rendered.txt")
            meta_path = (folder / source_file).with_suffix(".json") if source_file else None
            source_info = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path and meta_path.exists() else {}
            post_query, script_path = source_info.get("post_query"), source_info.get("script")
            source_key = (url, script_path, json.dumps(post_query, sort_keys=True), rendered)
            if source_key not in sources:  # many Evidence quote one source: download it once per run
                sources[source_key] = _fetch_live_paragraphs(folder, url, post_query, script_path, rendered)
            paragraphs, live_notes, live_sha256 = sources[source_key]
            if isinstance(paragraphs, Exception) and _is_site_down(paragraphs) and not (post_query or script_path or rendered):
                # a plain web page whose site is down: check the Wayback Machine (a removed page, 404/410, is not)
                archive_key = (url, front_matter.get("archive_url"))
                if archive_key not in archived:
                    archived[archive_key] = _fetch_archived_paragraphs(url, front_matter.get("archive_url"))
                archive_paragraphs, archive_snapshot_url = archived[archive_key]
                notes.append(f"live: {type(paragraphs).__name__}: {str(paragraphs)[:60]}")
                if isinstance(archive_paragraphs, Exception):
                    live = "unreachable"
                    notes.append(f"archive: {type(archive_paragraphs).__name__}: {str(archive_paragraphs)[:60]}")
                else:
                    live = f"archived {_snapshot_date(archive_snapshot_url)}: {match_quality(quote, normalize_text(' '.join(archive_paragraphs)))}"
                    notes.append(f"archive: {archive_snapshot_url}")
            elif isinstance(paragraphs, Exception):
                live = "unreachable"
                notes.append(f"{type(paragraphs).__name__}: {str(paragraphs)[:60]}")
            elif live_sha256 and live_sha256 == source_info.get("sha256"):
                # the same bytes the quote was cut from: a text match would only test the extraction again
                live = "unchanged"
                notes += live_notes
            else:
                live = match_quality(quote, normalize_text(" ".join(paragraphs)))
                notes += live_notes
        print(f"| {evidence_file.stem} | {cached} | {live} | {'; '.join(notes)} |")


def cmd_numbers(args: argparse.Namespace) -> None:
    """Advisory NUMBER check of case files: exit 0 whatever it finds, non-zero only for args missing file."""
    import ledger
    import numcheck
    evidence_dir = Path(args.folder) / "evidence"
    for case_file in map(Path, args.files):
        if not case_file.is_file():
            sys.exit(f"{case_file}: no such case file")
    for case_file in map(Path, args.files):
        lines = case_file.read_text(encoding="utf-8").splitlines()
        blocks: list[tuple[int, list[str], int]] = []
        current_block: tuple[int, list[str]] | None = None  # (header line index, header Evidence IDs, body end)
        for line_index, line in enumerate(lines):
            match = ledger.CLAIM_RE.match(line) or ledger.RESP_RE.match(line)
            if match or line.startswith("##"):
                if current_block:
                    blocks.append((*current_block, line_index))
                current_block = (line_index, ledger.ID_RE.findall(line)) if match else None
        if current_block:
            blocks.append((*current_block, len(lines)))
        for line_index, header_ids, end_index in blocks:
            body = "\n".join(lines[line_index + 1:end_index])
            evidence_ids = list(dict.fromkeys(header_ids + [linked_id or plain_id for linked_id, plain_id in numcheck.LINK_RE.findall(body)]))
            if evidence_ids:
                for problem in numcheck.check_prose(body, case_file.name, evidence_dir, extra_ids=evidence_ids, first_line=line_index + 2):
                    print(problem)


def cmd_lawdiff(args: argparse.Namespace) -> None:
    """Cache a bill's amending articles on one act, each lined up with the consolidated law's article before and
    after the change, in evidence/files/lawdiff/<law>-<bill>.txt (with a .json beside it, so quote and verify read
    it like any cached file). An amending article lawdiff.py can't apply is shown as both full texts."""
    import lawdiff
    folder = Path(args.folder)
    bill_path, bill_lines = load_lines(args.bill)
    law_path, law_lines = load_lines(args.law)

    def read_meta(path: Path) -> dict[str, Any]:
        path = path.with_suffix(".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def relative_path(path: Path) -> str:
        return os.path.relpath(path.resolve(), folder.resolve())

    bill_meta, law_meta = read_meta(bill_path), read_meta(law_path)
    law_abbreviation = lawdiff.abbreviation(law_meta.get("title", ""), law_lines) or law_path.stem
    bill_abbreviation = lawdiff.abbreviation(bill_meta.get("title", ""), bill_lines) or bill_path.stem
    law = lawdiff.law_articles(law_lines)
    name = lawdiff.act_name(law_meta.get("title", "")) or lawdiff.act_name(
        next((line for line in law_lines if lawdiff.act_name(line)), ""))
    section = lawdiff.act_section(lawdiff.bill_articles(bill_lines), name, wanted=args.articles)
    if not section:
        sys.exit(f"no article of the bill cites the act '{name}' as 'V Zakonu {name} (Uradni list …)': "
                 "name the amending articles with --articles")
    law_url, bill_url = law_meta.get("url", str(law_path)), bill_meta.get("url", str(bill_path))
    out_lines = [f"{law_abbreviation} as amended by {bill_abbreviation}, article by article. The text in force is the consolidated "
                 f"text ({law_url}); the amended text is worked out by evidence.py lawdiff from the bill ({bill_url}), "
                 "so quote it together with the amending article from the bill."]
    report: list[str] = []
    parsed = 0
    for article_number, body in section:
        amended_by = f"{article_number} člen {bill_abbreviation}"
        try:
            changes = lawdiff.apply_amendment(body, law)
        except lawdiff.Unparsed as error:
            target = lawdiff.amended_article(body)
            out_lines += [f"== {target} člen {law_abbreviation}, amended by {amended_by}: unparsed ({error})",
                          f"current article: {target} člen {law_abbreviation} in force",
                          lawdiff.render_article(target, law[target]["title"], law[target]["paras"]) if target in law
                          else "(not in the consolidated text)",
                          f"amending article: {amended_by}", f"{article_number} člen {lawdiff.one_line(body)}"]
            report.append(f"{target} člen: unparsed (by {article_number} člen): {error}")
            continue
        parsed += 1
        for target, (before, after) in changes.items():
            change_kind = "added" if before is None else "amended"
            out_lines += [f"== {target} člen {law_abbreviation}, {change_kind} by {amended_by}: parsed",
                          f"before: {target} člen {law_abbreviation} in force",
                          lawdiff.render_article(target, *before) if before else "(none: a new article)",
                          f"after: {target} člen {law_abbreviation} as amended by {amended_by}, worked out by lawdiff",
                          lawdiff.render_article(target, *after) if after else "(deleted)"]
            report.append(f"{target} člen: parsed (by {article_number} člen)")
    dest = folder / "evidence" / "files" / "lawdiff"
    dest.mkdir(parents=True, exist_ok=True)
    text_path = dest / (re.sub(r"[^A-Za-z0-9čšžČŠŽ.-]+", "-", f"{law_abbreviation}-{bill_abbreviation}") + ".txt")
    text_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    info = {"url": law_url, "bill_url": bill_url, "law_file": relative_path(law_path), "bill_file": relative_path(bill_path),
            "fetched": law_meta.get("fetched") or datetime.date.today().isoformat(), "kind": "lawdiff",
            "title": f"{law_abbreviation} as amended by {bill_abbreviation}", "paragraphs": len(out_lines),
            "amending_articles": len(section), "parsed": parsed}
    text_path.with_suffix(".json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"cached: {text_path.relative_to(folder)}  [{parsed} of {len(section)} amending articles parsed]")
    for report_line in report:
        print(report_line)
    if parsed < len(section):
        print("An unparsed article is shown as both full texts: the article in force and the amending article.")


def main() -> None:
    """Parses the command line and runs the chosen evidence command."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="cmd", required=True)

    subparser = subparsers.add_parser("fetch", help="download a URL into the debate's cache and search it", description="download a URL into the debate's cache and search it")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("url", help="address of the page or file to download")
    subparser.add_argument("keywords", nargs="*", help="words to search the text for (optional)")
    subparser.add_argument("--refresh", action="store_true", help="re-download even if cached")
    subparser.add_argument("--max", type=int, default=8, help="max hits per keyword (default 8)")
    subparser.add_argument("--render", action="store_true", help="load the page in headless Chromium (JavaScript sites)")
    subparser.add_argument("--archive", action="store_true", help="the latest Wayback Machine snapshot instead (site down)")
    subparser.set_defaults(fn=cmd_fetch)
    subparser = subparsers.add_parser("import", help="extract the text of a user-supplied file into evidence/files/user-<name>.txt", description="extract the text of a user-supplied file into evidence/files/user-<name>.txt")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("file", help="the original, normally in the project's sources/ folder")
    subparser.add_argument("--name", required=True, help="short slug for the cached text (user- is prefixed)")
    subparser.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    subparser.set_defaults(fn=cmd_import)
    subparser = subparsers.add_parser("sources", help="list sources already cached in evidence/files/", description="list sources already cached in evidence/files/")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("keywords", nargs="*", help="words to search the text for (optional)")
    subparser.set_defaults(fn=cmd_sources)

    subparser = subparsers.add_parser("pxweb", help="statistical tables via the PxWeb API (SiStat by default)", description="statistical tables via the PxWeb API (SiStat by default)")
    subparser.add_argument("action", choices=["search", "meta", "fetch"], help="search tables, show a table's metadata, or fetch its rows")
    subparser.add_argument("args", nargs="*", help="search: words | meta: table [CODE [keyword]] | fetch: table CODE=v1,v2 …")
    subparser.add_argument("--folder", help="debate folder (fetch only)")
    subparser.add_argument("--base", default=PXWEB_BASE, help=f"PxWeb API base (default {PXWEB_BASE})")
    subparser.add_argument("--max", type=int, default=20, help="tables or rows to print (default 20)")
    subparser.add_argument("--refresh", action="store_true", help="re-download even if cached")
    subparser.set_defaults(fn=cmd_pxweb)

    subparser = subparsers.add_parser("papers", help="find research papers in OpenAlex, or look one up by DOI", description="find research papers in OpenAlex, or look one up by DOI")
    subparser.add_argument("words", nargs="*", help="search words, or one DOI / OpenAlex id for the paper's details")
    subparser.add_argument("--check", action="store_true", help="only say whether OPENALEX_API_KEY is set")
    subparser.add_argument("--since", type=int, metavar="YEAR", help="published in this year or later")
    subparser.add_argument("--reviews", action="store_true", help="only reviews: a review, meta-analysis, meta-regression, survey or synthesis in the title")
    subparser.add_argument("--open", action="store_true", help="only papers with an open-access copy")
    subparser.add_argument("--max", type=int, default=10, help="papers to list (default 10)")
    subparser.set_defaults(fn=cmd_papers)

    subparser = subparsers.add_parser("data", help="run a pinned stats script (sistat, wbgapi, sdmx1 …) and cache its rows as text", description="run a pinned stats script (sistat, wbgapi, sdmx1 …) and cache its rows as text")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("script", help="PEP 723 script; its last output line is JSON {title, url, rows}")
    subparser.add_argument("--max", type=int, default=20, help="rows to print (default 20)")
    subparser.add_argument("--refresh", action="store_true", help="re-run even if the script is unchanged")
    subparser.set_defaults(fn=cmd_data)

    subparser = subparsers.add_parser("search", help="keyword hits in a cached/local file", description="keyword hits in a cached/local file")
    subparser.add_argument("file", help="cached .txt (or local .pdf/.txt) file to read")
    subparser.add_argument("keywords", nargs="+", help="words to search the file for")
    subparser.add_argument("--max", type=int, default=8, help="max hits per keyword (default 8)")
    subparser.set_defaults(fn=cmd_search)

    subparser = subparsers.add_parser("show", help="print paragraphs A-B of a cached/local file", description="print paragraphs A-B of a cached/local file")
    subparser.add_argument("file", help="cached .txt (or local .pdf/.txt) file to read")
    subparser.add_argument("range", help="paragraph range A-B, e.g. 12-15")
    subparser.set_defaults(fn=cmd_show)

    subparser = subparsers.add_parser("quote", help="write an Evidence file quoting paragraphs A-B verbatim", description="write an Evidence file quoting paragraphs A-B verbatim")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("file", help="cached .txt (or local .pdf/.txt) the quote comes from")
    subparser.add_argument("range", help="paragraph range A-B of the quote")
    subparser.add_argument("--id", required=True, help="the new Evidence id, e.g. E-CON-B-040")
    subparser.add_argument("--added-by", required=True, help="who adds the Evidence (the debater's name)")
    subparser.add_argument("--stage", required=True, help="the debate stage in which the Evidence is added")
    subparser.add_argument("--title", required=True, help="title of the source")
    subparser.add_argument("--author", default="unknown", help="author of the source (default unknown)")
    subparser.add_argument("--publisher", required=True, help="publisher of the source")
    subparser.add_argument("--published", default="unknown", help="publication date of the source (default unknown)")
    subparser.add_argument("--language", required=True, help="language of the source text, e.g. sl or en")
    subparser.add_argument("--from", dest="start_at", help="start the quote at this exact text within paragraph A")
    subparser.add_argument("--to", dest="end_after", help="end the quote after this exact text within paragraph B")
    subparser.add_argument("--context", type=int, default=1, help="paragraphs of context before and after (default 1)")
    subparser.add_argument("--translation", help="translation of the quote into the Report language")
    subparser.add_argument("--url", help="override the source URL (default: from the cache metadata)")
    subparser.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    subparser.set_defaults(fn=cmd_quote)

    subparser = subparsers.add_parser("calc", help="write an Evidence file that computes a number from numbers in other Evidence", description="write an Evidence file that computes a number from numbers in other Evidence")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("formula", help='e.g. "E-CON-B-040:5159.12 / (1 - E-PRO-B-046:36.83 / 100)"')
    subparser.add_argument("--id", required=True, help="the new Evidence id, e.g. E-CON-B-040")
    subparser.add_argument("--added-by", required=True, help="who adds the Evidence (the debater's name)")
    subparser.add_argument("--stage", required=True, help="the debate stage in which the Evidence is added")
    subparser.add_argument("--title", required=True, help="what the result is, e.g. 'Gross wage at which the cap starts, EUR a month'")
    subparser.add_argument("--method", required=True, help="one or two sentences: what each input is, and why the formula combines them so")
    subparser.add_argument("--at", action="append", default=[], metavar="ID:VALUE=WORDS",
                   help="words that stand next to an input's number in its Evidence, to pick the passage when the "
                        "number stands in more than one place (repeatable)")
    subparser.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    subparser.set_defaults(fn=cmd_calc)

    subparser = subparsers.add_parser("numbers", help="advisory: numbers in case-file Claims and responses that their Evidence does not state", description="advisory: numbers in case-file Claims and responses that their Evidence does not state")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("files", nargs="+", help="case files, as given")
    subparser.set_defaults(fn=cmd_numbers)
    subparser = subparsers.add_parser("lawdiff", help="line up a bill's amending articles with the consolidated law, before and after", description="line up a bill's amending articles with the consolidated law, before and after")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("bill", help="cached text of the bill (or amending act)")
    subparser.add_argument("law", help="cached text of the consolidated law it amends (PIS, reference/sites.md)")
    subparser.add_argument("--articles", help="the bill's amending articles to use, e.g. 15,16,17 (default: the act's section)")
    subparser.set_defaults(fn=cmd_lawdiff)

    subparser = subparsers.add_parser("archive", help="snapshot quoted web pages in the Wayback Machine (needs EVIDENCE_ARCHIVE=1)", description="snapshot quoted web pages in the Wayback Machine (needs EVIDENCE_ARCHIVE=1)")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.set_defaults(fn=cmd_archive)

    subparser = subparsers.add_parser("verify", help="check Evidence quotes against cached and/or live sources", description="check Evidence quotes against cached and/or live sources")
    subparser.add_argument("folder", help="the debate folder (the one holding evidence/)")
    subparser.add_argument("ids", nargs="*", help="Evidence ids to check (default: all in the folder)")
    subparser.add_argument("--live", action="store_true", help="also re-download every http source")
    subparser.set_defaults(fn=cmd_verify)

    args = parser.parse_args()
    if getattr(args, "folder", None):
        args.folder = str(work_dir(args.folder))
    args.fn(args)


if __name__ == "__main__":
    main()
