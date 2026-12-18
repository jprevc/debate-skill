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

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_BYTES = 40_000_000
SHOW_MAX_LINES = 40
SHOW_MAX_CHARS = 14_000


# ---------- download & convert ----------

def _body(r: http.client.HTTPResponse) -> bytes:
    """The response body, decompressed: some servers (the Wayback Machine's id_ replies among them) send gzip
    or deflate although the request asks for no encoding. Brotli would need a library and is left as it is."""
    raw = r.read(MAX_BYTES)
    enc = (r.headers.get("Content-Encoding") or "").strip().lower()
    if enc in ("gzip", "x-gzip"):
        return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:  # raw deflate, without the zlib header
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def _get(url: str) -> tuple[bytes, str, bool]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return _body(r), r.headers.get("Content-Type", ""), False
    except urllib.error.URLError as e:
        if "CERTIFICATE" not in str(e).upper():
            raise
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=40, context=ctx) as r:
        return _body(r), r.headers.get("Content-Type", ""), True


class _Text(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
             "section", "article", "blockquote", "pre", "header", "footer", "nav", "aside", "main",
             "figure", "figcaption", "dd", "dt", "hr", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip, self.title, self._in_title = 0, "", False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title" and not self.title:
            self._in_title = True
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag == "td" or tag == "th":
            self.out.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def _decode(raw: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type, re.I) or re.search(rb'charset=["\']?([\w-]+)', raw[:4000], re.I)
    tried: list[str] = []
    if m:
        cs = m.group(1)
        tried.append(cs.decode() if isinstance(cs, bytes) else cs)
    for cs in tried + ["utf-8", "cp1250"]:
        try:
            return raw.decode(cs)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1")


def _paragraphs(lines: Iterable[str]) -> list[str]:
    """Collapse whitespace, one paragraph per line, drop empties and consecutive duplicates."""
    out: list[str] = []
    for ln in lines:
        ln = re.sub(r"\s+", " ", ln.replace("­", "")).strip()
        if ln and (not out or out[-1] != ln):
            out.append(ln)
    return out


def _pdf_to_paragraphs(pdf_path: Path | str) -> list[str]:
    txt = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf_path), "-"],
                         capture_output=True, text=True, check=True).stdout
    raw_lines = [ln.strip() for ln in txt.replace("\f", "\n\n").splitlines()]
    lengths = sorted(len(ln) for ln in raw_lines if len(ln) > 20)
    median = lengths[len(lengths) // 2] if lengths else 80
    paras: list[str] = []
    cur: list[str] = []
    for ln in raw_lines:
        if re.fullmatch(r"\d{1,4}|- ?\d{1,4} ?-|\d+ ?/ ?\d+", ln):
            continue  # page numbers
        if not ln:
            if cur:
                paras.append(" ".join(cur))
                cur = []
            continue
        cur.append(ln)
        # A visibly short line ends a paragraph (last line of a paragraph, or a heading).
        if len(ln) < 0.8 * median:
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return _paragraphs(paras)


def to_paragraphs(raw: bytes, content_type: str, workdir: Path | str) -> tuple[list[str], str, str]:
    """Return (paragraphs, title, kind)."""
    if raw[:5] == b"%PDF-":
        p = Path(workdir) / "tmp.pdf"
        p.write_bytes(raw)
        try:
            return _pdf_to_paragraphs(p), "", "pdf"
        finally:
            p.unlink(missing_ok=True)
    text = _decode(raw, content_type)
    if "html" in content_type.lower() or re.search(r"<html|<body|<p[ >]", text[:5000], re.I):
        parser = _Text()
        parser.feed(text)
        return _paragraphs("".join(parser.out).split("\n")), html.unescape(parser.title).strip(), "html"
    return _paragraphs(text.splitlines()), "", "text"


def cache_name(url: str) -> str:
    """Returns a file-name stem for a URL: a readable slug of the address plus a short hash, so each URL caches to its own file."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", re.sub(r"^https?://(www\.)?", "", url)).strip("-")[:60]
    return f"{slug}-{hashlib.sha1(url.encode()).hexdigest()[:8]}"


RENDER = Path(__file__).with_name("render.py")
DOC_LINK = re.compile(r"\.(pdf|docx?|odt|rtf)(\?|#|$)|/api/|download|prenos|objava|dokument", re.I)


def _render(url: str) -> tuple[bytes, str, Meta]:
    """Rendered HTML via scripts/render.py (headless Chromium through `uv run --script`)."""
    r = subprocess.run(["uv", "run", "--quiet", "--script", str(RENDER), url],
                       capture_output=True, text=True, timeout=240)
    if r.returncode != 0:
        raise RuntimeError(f"render failed: {(r.stderr or r.stdout).strip()[-400:]}")
    out = json.loads(r.stdout)
    return out["html"].encode("utf-8"), "text/html; charset=utf-8", out


def fetch_to_cache(folder: Path | str, url: str, *, refresh: bool = False, render: bool = False,
                   archive: bool = False) -> tuple[Path, Meta]:
    """Downloads a URL into the debate's web cache and returns the cached text path and its metadata; a cached copy is reused unless `refresh` is set."""
    if render and archive:
        raise ValueError("--render and --archive don't combine: the archive keeps what the site served")
    web = Path(folder) / "evidence" / "files" / "web"
    web.mkdir(parents=True, exist_ok=True)
    base = web / (cache_name(url) + ("-rendered" if render else "-archived" if archive else ""))
    txt, meta = base.with_suffix(".txt"), base.with_suffix(".json")
    if txt.exists() and not refresh:
        return txt, json.loads(meta.read_text(encoding="utf-8"))
    extra: Meta = {}
    if archive:
        snapshot = _latest_snapshot(url)
        if not snapshot:
            raise LookupError("the Wayback Machine has no snapshot of this URL")
        raw, ctype, insecure = _get_snapshot(snapshot)
        extra = {"archive_url": snapshot, "archived": _snapshot_date(snapshot)}
    elif render:
        raw, ctype, out = _render(url)
        insecure = False
        extra = {"rendered": True, "final_url": out["url"], "status": out["status"],
                 "links": list({h: [t, h] for t, h in out["links"] if h.startswith("http")}.values())[:600]}
    else:
        raw, ctype, insecure = _get(url)
    paras, title, kind = to_paragraphs(raw, ctype, web)
    if kind == "pdf":
        base.with_suffix(".pdf").write_bytes(raw)
    txt.write_text("\n".join(paras) + "\n", encoding="utf-8")
    info = {"url": url, "fetched": datetime.date.today().isoformat(), "content_type": ctype, "kind": kind,
            "title": title, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "paragraphs": len(paras), "tls_unverified": insecure, **extra}
    meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return txt, info


# ---------- the Wayback Machine (archive.org) ----------

WAYBACK_API = "https://archive.org/wayback/available?url="
SNAPSHOT_RE = re.compile(r"^https?://web\.archive\.org/web/(\d{14})[a-z_]*/(.+)$")


def _snapshot_date(snapshot_url: str | None) -> str:
    m = SNAPSHOT_RE.match(snapshot_url or "")
    return f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:8]}" if m else ""


def _latest_snapshot(url: str) -> str | None:
    """The URL of the latest Wayback Machine snapshot of url, or None."""
    raw, _, _ = _get(WAYBACK_API + urllib.parse.quote(url, safe=""))
    closest = (json.loads(raw).get("archived_snapshots") or {}).get("closest") or {}
    ok = closest.get("available") and str(closest.get("status")) == "200"  # not a capture of an error or redirect
    return closest.get("url") if ok and SNAPSHOT_RE.match(closest.get("url", "")) else None


def _get_snapshot(snapshot_url: str) -> tuple[bytes, str, bool]:
    """The archived bytes as the site served them (the id_ form leaves out the Wayback Machine's toolbar)."""
    m = SNAPSHOT_RE.match(snapshot_url)
    if not m:
        raise ValueError(f"not a Wayback Machine snapshot URL: {snapshot_url}")
    return _get(f"https://web.archive.org/web/{m[1]}id_/{m[2]}")


def _save_page_now(url: str) -> str:
    """Ask the Wayback Machine to snapshot url now (Save Page Now); the snapshot's URL, or an exception."""
    req = urllib.request.Request("https://web.archive.org/save/" + url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        for cand in (r.geturl(), r.headers.get("Content-Location", ""), r.headers.get("Location", "")):
            cand = urllib.parse.urljoin("https://web.archive.org/", cand or "")
            if SNAPSHOT_RE.match(cand):
                return cand
    raise RuntimeError("Save Page Now gave no snapshot URL")


def _archiving() -> bool:
    """EVIDENCE_ARCHIVE turns on snapshots of quoted pages; off by default, since it sends each URL to archive.org."""
    return os.environ.get("EVIDENCE_ARCHIVE", "").strip().lower() not in ("", "0", "off", "false", "no")


def _known_snapshot(meta: Mapping[str, Any]) -> str | None:
    return meta.get("archive_url") or meta.get("snapshot_url")


def _save_snapshot(meta_file: Path, meta: Meta) -> str | None:
    """Save Page Now for a fetched web page, recorded in its cache metadata so each page is sent once."""
    fresh = json.loads(meta_file.read_text(encoding="utf-8"))  # another Advocate may have saved it meanwhile
    if not _known_snapshot(fresh):
        fresh["snapshot_url"] = _save_page_now(fresh["url"])
        tmp = meta_file.with_name(f".{meta_file.name}.{os.getpid()}")
        tmp.write_text(json.dumps(fresh, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, meta_file)  # atomic: a parallel quote never reads half a file
    meta.update(fresh)
    return _known_snapshot(fresh)


def _is_web_page(folder: Path | str, meta_file: Path | str, meta: Mapping[str, Any]) -> bool:
    """A page `fetch` cached in evidence/files/web/ (not a pxweb query, a data script or a user's file)."""
    return (str(meta.get("url", "")).startswith("http") and meta.get("kind") in ("html", "pdf", "text")
            and not meta.get("user_supplied") and not meta.get("post_query")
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

_TRANS = str.maketrans({"„": '"', "“": '"', "”": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "‚": "'",
                        "–": "-", "—": "-", "‑": "-", " ": " ", "­": ""})


def normalize_text(s: str, *, fold_accents: bool = False) -> str:
    """Returns the text normalized for matching: Unicode-folded, case-folded, whitespace collapsed, and accents removed when `fold_accents` is set."""
    s = unicodedata.normalize("NFKC", s).translate(_TRANS).casefold()
    if fold_accents:
        s = "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip()


def match_quality(quote: str, haystack_norm: str) -> Quality:
    """exact | partial | missing. Ellipses split the quote into segments checked separately."""
    segs = [normalize_text(x) for x in re.split(r"\[\s*(?:\.\.\.|…)\s*\]|…|\.\.\.", quote)]
    segs = [s for s in segs if len(s) > 3]
    if not segs:
        return "missing"
    if all(s in haystack_norm for s in segs):
        return "exact"
    words = normalize_text(quote).split()
    n = 6
    if len(words) < n:
        return "missing"
    shingles = [" ".join(words[i:i + n]) for i in range(len(words) - n + 1)]
    hit = sum(1 for sh in shingles if sh in haystack_norm) / len(shingles)
    return "partial" if hit >= 0.6 else "missing"


# ---------- subcommands ----------

def print_hits(lines: Sequence[str], keywords: Sequence[str], max_hits: int) -> None:
    """Prints the paragraphs that contain each keyword (up to `max_hits` per keyword), or the first lines when there are no keywords."""
    if not keywords:
        for i, ln in enumerate(lines[:15], 1):
            print(f"L{i}: {ln[:200]}")
        return
    for kw in keywords:
        k = normalize_text(kw, fold_accents=True)
        hits = [i for i, ln in enumerate(lines, 1) if k in normalize_text(ln, fold_accents=True)]
        print(f"== '{kw}': {len(hits)} paragraph(s)" + (f", first {max_hits} shown" if len(hits) > max_hits else ""))
        for i in hits[:max_hits]:
            ln = lines[i - 1]
            pos = normalize_text(ln, fold_accents=True).find(k)
            start = max(0, pos - 110)
            snippet = ln[start:start + 260]
            print(f"L{i}: {'…' if start else ''}{snippet}{'…' if start + 260 < len(ln) else ''}")


def cmd_fetch(a: argparse.Namespace) -> None:
    """Runs the `fetch` command: downloads a URL into the cache, then prints keyword hits; exits with status 1 and a hint if the download fails."""
    try:
        txt, info = fetch_to_cache(a.folder, a.url, refresh=a.refresh, render=a.render, archive=a.archive)
    except Exception as e:  # noqa: BLE001 - report any failure as one line
        print(f"FAILED {a.url}: {type(e).__name__}: {e}")
        hint = "" if a.render or a.archive else \
            " If the site is down, retry with --archive. If the page needs JavaScript, retry with --render."
        print(f"→{hint} If this source matters, raise an Evidence Request (paywall/blocked) or try another URL.")
        sys.exit(1)
    rel = txt.relative_to(Path(a.folder))
    flag = " (TLS certificate NOT verified)" if info.get("tls_unverified") else ""
    if info.get("archive_url"):
        flag += f" (archived {info['archived']}: {info['archive_url']})"
    print(f"cached: {rel}  [{info['kind']}, {info['paragraphs']} paragraphs, fetched {info['fetched']}]{flag}")
    if info.get("title"):
        print(f"title: {info['title']}")
    lines = txt.read_text(encoding="utf-8").splitlines()
    if not a.render and not a.archive and info["kind"] == "html" and sum(map(len, lines)) < 1500:
        print("note: very little text; if the page needs JavaScript, retry with --render.")
    print_hits(lines, a.keywords, a.max)
    if info.get("links"):
        ks = [normalize_text(k, fold_accents=True) for k in a.keywords]
        links = [link for link in info["links"]
                 if DOC_LINK.search(link[1]) or any(k in normalize_text(link[0] + " " + link[1], fold_accents=True) for k in ks)]
        print(f"== document links and links matching the keywords ({len(links)}{', first 25 shown' if len(links) > 25 else ''}); fetch one to read it:")
        for text, href in links[:25]:
            print(f"  {text[:80] or '(no text)'} -> {href}")


def cmd_import(a: argparse.Namespace) -> None:
    """Runs the `import` command: copies a user-supplied file into the debate's evidence cache as a searchable text source."""
    src = Path(a.file).resolve()
    if not src.is_file():
        sys.exit(f"{a.file}: no such file")
    folder = Path(a.folder).resolve()
    files = folder / "evidence" / "files"
    files.mkdir(parents=True, exist_ok=True)
    name = "user-" + re.sub(r"[^a-zA-Z0-9]+", "-", re.sub(r"^user-", "", a.name)).strip("-")
    txt, meta = files / f"{name}.txt", files / f"{name}.json"
    if txt.exists() and not a.force:
        sys.exit(f"{txt.relative_to(folder)} exists; pick another --name (or --force)")
    raw = src.read_bytes()
    paras, title, kind = to_paragraphs(raw, "text/html" if src.suffix.lower() in (".html", ".htm") else "", files)
    txt.write_text("\n".join(paras) + "\n", encoding="utf-8")
    info = {"url": os.path.relpath(src, folder), "original": str(src), "fetched": datetime.date.today().isoformat(),
            "content_type": "", "kind": kind, "title": title, "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw), "paragraphs": len(paras), "user_supplied": True}
    meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"imported: {txt.relative_to(folder)}  [{kind}, {len(paras)} paragraphs] from {info['url']}")
    if title:
        print(f"title: {title}")
    if sum(map(len, paras)) < 1500:
        print("note: very little text; a scanned PDF needs OCR, a saved web page may need its live URL fetched with --render.")


def work_dir(folder: Path | str) -> Path:
    """The agent/ folder, given it or the project folder that holds it."""
    p = Path(folder)
    return p / "agent" if (p / "agent").is_dir() else p


def cmd_sources(a: argparse.Namespace) -> None:
    """Runs the `sources` command: lists the cached sources, with keyword hit counts when keywords are given."""
    files = Path(a.folder) / "evidence" / "files"
    ks = [normalize_text(k, fold_accents=True) for k in a.keywords]
    rows = []
    for txt in sorted(files.rglob("*.txt")):
        meta = txt.with_suffix(".json")
        info = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        label = " ".join([txt.name, info.get("title", ""), info.get("url", "")])
        body = normalize_text(txt.read_text(encoding="utf-8", errors="replace"), fold_accents=True) if ks else ""
        hits = {k: body.count(k) for k in ks}
        if ks and not (any(k in normalize_text(label, fold_accents=True) for k in ks) or any(hits.values())):
            continue
        rows.append((txt, info, hits))
    print(f"{len(rows)} cached source(s){' matching ' + ', '.join(a.keywords) if ks else ''}:")
    for txt, info, hits in rows:
        h = "  hits: " + ", ".join(f"{k}={n}" for k, n in hits.items()) if hits else ""
        print(f"- {txt.relative_to(Path(a.folder))}  {info.get('title', '')[:90]}  <{info.get('url', 'local file')}>{h}")


# ---------- PxWeb statistical APIs (SiStat and other PxWeb databases) ----------

PXWEB_BASE = "https://pxweb.stat.si/SiStatData/api/v1/sl/Data"


def _px_url(table: str, base: str) -> str:
    return table if table.startswith("http") else f"{base.rstrip('/')}/{table}"


def _px_json(url: str, *, body: Mapping[str, Any] | None = None) -> tuple[bytes, str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Content-Type": "application/json"})
    for attempt in range(4):  # PxWeb servers rate-limit (typically ~30 calls / 10 s) and reset connections
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read(MAX_BYTES), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:
                raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt == 3:
                raise
        import time
        time.sleep(3 * (attempt + 1))
    raise AssertionError("unreachable: the last attempt returns or raises")


def _px_query(selections: Iterable[str]) -> list[dict[str, Any]]:
    """CODE=v1,v2 | CODE=top:N | CODE=* -> PxWeb query list."""
    q: list[dict[str, Any]] = []
    for sel in selections:
        code, _, vals = sel.partition("=")
        if not vals:
            sys.exit(f"bad selection '{sel}': use CODE=v1,v2 or CODE=top:N or CODE=*")
        f: dict[str, Any]
        if vals == "*":
            f = {"filter": "all", "values": ["*"]}
        elif vals.startswith("top:"):
            f = {"filter": "top", "values": [vals[4:]]}
        else:
            f = {"filter": "item", "values": vals.split(",")}
        q.append({"code": code, "selection": f})
    return q


def _px_rows(raw: bytes, ctype: str) -> list[str]:
    """CSV -> one self-describing paragraph per row: 'COL: value | COL: value | …'."""
    import csv
    import io
    rows = list(csv.reader(io.StringIO(_decode(raw, ctype))))
    if not rows:
        return []
    head = rows[0]
    return [" | ".join(head)] + [" | ".join(f"{h}: {v}" for h, v in zip(head, r, strict=False)) for r in rows[1:]]


def px_fetch_to_cache(folder: Path | str, url: str, query: list[dict[str, Any]],
                      *, refresh: bool = False) -> tuple[Path, Meta]:
    """Queries a PxWeb table and returns the cached CSV text path and its metadata; a cached copy is reused unless `refresh` is set."""
    body = {"query": query, "response": {"format": "csv"}}
    web = Path(folder) / "evidence" / "files" / "web"
    web.mkdir(parents=True, exist_ok=True)
    base = web / (cache_name(url + json.dumps(query, sort_keys=True)) + "-pxweb")
    txt, meta = base.with_suffix(".txt"), base.with_suffix(".json")
    if txt.exists() and not refresh:
        return txt, json.loads(meta.read_text(encoding="utf-8"))
    title = json.loads(_px_json(url)[0]).get("title", "")
    raw, ctype = _px_json(url, body=body)
    paras = _px_rows(raw, ctype)
    txt.write_text("\n".join(paras) + "\n", encoding="utf-8")
    info = {"url": url, "fetched": datetime.date.today().isoformat(), "content_type": ctype, "kind": "pxweb",
            "title": title, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "paragraphs": len(paras), "tls_unverified": False, "post_query": body}
    meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return txt, info


def cmd_pxweb(a: argparse.Namespace) -> None:
    """Runs the `pxweb` command, and exits with status 1 and a hint when the server answers with an error or cannot be reached."""
    try:
        _pxweb(a)
    except urllib.error.HTTPError as e:
        print(f"FAILED: HTTP {e.code} {e.read()[:300].decode('utf-8', 'replace')}")
        print("→ Check the table id and codes with `pxweb meta`; every variable that can't be omitted needs a selection.")
        sys.exit(1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        print(f"FAILED: {type(e).__name__}: {e}. The server may be rate-limiting: wait a minute and retry.")
        sys.exit(1)


def _pxweb(a: argparse.Namespace) -> None:
    if a.action == "search":
        q = " ".join(a.args)
        res = json.loads(_px_json(f"{a.base}?query={urllib.parse.quote(q)}")[0])
        print(f"{len(res)} table(s) for '{q}' (use a trailing * to match word stems, e.g. pokojnin*)"
              + (f", first {a.max} shown" if len(res) > a.max else ""))
        for t in res[:a.max]:
            print(f"- {t['id']}  {t['title']}  [published {t.get('published', '')[:10]}]")
    elif a.action == "meta":
        if not a.args:
            sys.exit("usage: pxweb meta <table> [CODE [keyword]]")
        d = json.loads(_px_json(_px_url(a.args[0], a.base))[0])
        if len(a.args) == 1:
            print(d.get("title", ""))
            for v in d["variables"]:
                pairs = [f"{c}={t}" for c, t in zip(v["values"], v["valueTexts"], strict=False)]
                more = f" … (+{len(pairs) - 8}; list with: pxweb meta {a.args[0]} {v['code']})" if len(pairs) > 8 else ""
                tags = "".join([" [time]" if v.get("time") else "", " [can omit]" if v.get("elimination") else ""])
                print(f"{v['code']} — {v['text']}{tags}: {'; '.join(pairs[:8])}{more}")
        else:
            v = next((v for v in d["variables"] if v["code"] == a.args[1]), None)
            if not v:
                sys.exit(f"no variable {a.args[1]}")
            kw = normalize_text(" ".join(a.args[2:]), fold_accents=True)
            for c, t in zip(v["values"], v["valueTexts"], strict=False):
                if kw in normalize_text(t, fold_accents=True):
                    print(f"{c}={t}")
    else:  # fetch
        if not a.args:
            sys.exit("usage: pxweb fetch <table> CODE=v1,v2 … (with --folder)")
        if not a.folder:
            sys.exit("pxweb fetch needs --folder <debate folder>")
        url = _px_url(a.args[0], a.base)
        txt, info = px_fetch_to_cache(a.folder, url, _px_query(a.args[1:]), refresh=a.refresh)
        print(f"cached: {txt.relative_to(Path(a.folder))}  [pxweb, {info['paragraphs'] - 1} rows]  {info['title']}")
        lines = txt.read_text(encoding="utf-8").splitlines()
        for i, ln in enumerate(lines[:a.max + 1], 1):
            print(f"L{i}: {ln[:300]}")
        if len(lines) > a.max + 1:
            print(f"… {len(lines) - a.max - 1} more rows; read them with show, or narrow the selection.")


# ---------- research papers (OpenAlex) ----------

OPENALEX = "https://api.openalex.org"


REVIEW_WORDS = 'review OR meta-analysis OR "meta analysis" OR meta-regression OR survey OR synthesis'


class BudgetSpent(Exception):
    """OpenAlex's daily budget (the key's, or the network's shared one without a key) is used up."""


_budget: dict[str, str] = {}  # X-RateLimit-* headers of the last OpenAlex response


def _openalex(path: str, params: Mapping[str, str | int]) -> Meta:
    key = os.environ.get("OPENALEX_API_KEY")
    if key:
        params = {**params, "api_key": key}
    url = f"{OPENALEX}{path}?{urllib.parse.urlencode(params)}" if params else f"{OPENALEX}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                _budget.update({k.lower(): v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit-")})
                return json.loads(r.read(MAX_BYTES))
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            try:
                body = json.loads(e.read(MAX_BYTES))
            except ValueError:
                body = {}
            if body.get("reason") == "daily_budget" or body.get("error") == "not_enough_credits":
                raise BudgetSpent(e.headers.get("X-RateLimit-Reset")) from e
            if attempt == 3:  # a per-second limit: wait as told, then retry
                raise
            import time
            time.sleep(min(float(e.headers.get("Retry-After") or 1), 30))
    raise AssertionError("unreachable: the last attempt returns or raises")


def _hours(seconds: str | int | None) -> str:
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
              f"it resets {_hours(_budget.get('x-ratelimit-reset'))}. Search only for what your Claims need.")


def _work_kind(w: Meta) -> str:
    """article | review | preprint | book … with the venue type, and RETRACTED when it is."""
    src = (w.get("primary_location") or {}).get("source") or {}
    kind = w.get("type", "?")
    if kind == "article" and src.get("type") == "repository":
        kind = "preprint"
    return kind + (" · RETRACTED" if w.get("is_retracted") else "")


def _copies(w: Meta) -> list[tuple[str, str, str, str]]:
    seen: set[str] = set()
    out: list[tuple[str, str, str, str]] = []
    for loc in w.get("locations") or []:
        url = loc.get("pdf_url") or loc.get("landing_page_url")
        if not url or url in seen:
            continue
        seen.add(url)
        src = loc.get("source") or {}
        out.append((url, loc.get("version") or "version unknown", src.get("type") or "?",
                    "open" if loc.get("is_oa") else "closed"))
    return out


def _abstract(w: Meta) -> str:
    inv = w.get("abstract_inverted_index") or {}
    pos = sorted((i, word) for word, idx in inv.items() for i in idx)
    return " ".join(word for _, word in pos)


def cmd_papers(a: argparse.Namespace) -> None:
    """Runs the `papers` command: searches OpenAlex for papers, and prints a warning when the OpenAlex budget is spent."""
    try:
        _papers(a)
        _budget_warning()
    except BudgetSpent as e:
        if os.environ.get("OPENALEX_API_KEY"):
            print(f"WARNING: OpenAlex budget used up: this key's daily budget is spent; it resets {_hours(str(e))}. "
                  "Until then, find papers with WebSearch and Google Scholar, and fetch them as usual.")
        else:
            print(f"WARNING: OpenAlex budget used up: the shared daily budget for this network is spent; it resets "
                  f"{_hours(str(e))}. Until then, find papers with WebSearch and Google Scholar. A free key "
                  "(https://openalex.org/settings/api, set as OPENALEX_API_KEY) has its own, ten times larger budget.")
        sys.exit(1)
    except urllib.error.HTTPError as e:
        print(f"FAILED: HTTP {e.code} {e.read()[:300].decode('utf-8', 'replace')}")
        if e.code in (401, 403) and os.environ.get("OPENALEX_API_KEY"):
            print("WARNING: OpenAlex refused OPENALEX_API_KEY: check the key at https://openalex.org/settings/api.")
        sys.exit(1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        sys.exit(1)


NO_KEY = ("WARNING: OPENALEX_API_KEY is not set, so paper searches share one small free daily budget with everyone "
          "on this network, and can stop working mid-debate. A free key: https://openalex.org/settings/api; set it "
          "as OPENALEX_API_KEY (in Claude Code, under \"env\" in ~/.claude/settings.json) and start a new session.")


def _papers(a: argparse.Namespace) -> None:
    if not os.environ.get("OPENALEX_API_KEY"):
        print(NO_KEY)
    if a.check:
        if os.environ.get("OPENALEX_API_KEY"):
            r = _openalex("/rate-limit", {})["rate_limit"]  # free: costs no budget
            left, total = r["daily_remaining_usd"], r["daily_budget_usd"]
            print(f"OPENALEX_API_KEY is set: {left / total:.0%} of today's budget left, "
                  f"about {round(left / 0.001)} searches; it resets {_hours(r.get('resets_in_seconds'))}.")
            if left < total / 10:
                print("WARNING: OpenAlex budget low: fewer than a tenth of today's searches are left.")
        return
    if not a.words:
        sys.exit("usage: papers <words …> | <DOI>   (or --check)")
    q = " ".join(a.words).strip()
    one = re.match(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\S+)$", q, re.I) or re.match(r"^(W\d+)$", q)
    if one:
        ident = one.group(1)
        w = _openalex(f"/works/{'doi:' + ident if ident.startswith('10.') else ident}", {})
        venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name", "no venue")
        authors = [x["author"]["display_name"] for x in w.get("authorships", [])]
        print(f"{w['display_name']}\n{w.get('publication_date', w.get('publication_year'))} · {_work_kind(w)} · {venue}"
              f" · cited {w.get('cited_by_count', 0)} · {w.get('doi') or w['id']}")
        print("authors: " + (", ".join(authors[:8]) + (f" … (+{len(authors) - 8})" if len(authors) > 8 else "") or "unknown"))
        funders = [f.get("display_name", "") for f in w.get("funders") or []]
        print("funders: " + (", ".join(funders) if funders else "none recorded (read the paper's acknowledgements)"))
        print("copies (fetch the published version where you can):")
        for url, ver, st, oa in _copies(w) or [("none listed", "", "", "")]:
            print(f"  - {url}  [{ver}, {st}, {oa}]")
        ab = _abstract(w)
        print("abstract: " + (ab[:1500] + (" …" if len(ab) > 1500 else "") if ab else "none in OpenAlex"))
        return
    filters = []
    if a.since:
        filters.append(f"publication_year:>{a.since - 1}")
    if a.reviews:  # by title, not type:review: economics reviews are typed "article", and type:review is mostly medicine
        filters += [f"title.search:({REVIEW_WORDS})", "type:!dataset", "type:!book-review"]
    if a.open:
        filters.append("is_oa:true")
    params = {"search": q, "per-page": a.max,
              "select": "id,doi,display_name,publication_year,type,cited_by_count,is_retracted,"
                        "primary_location,locations"}
    if filters:
        params["filter"] = ",".join(filters)
    res = _openalex("/works", params)
    print(f"{res['meta']['count']} work(s) for '{q}', {len(res['results'])} shown")
    for w in res["results"]:
        venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name", "no venue")
        doi = (w.get("doi") or "").replace("https://doi.org/", "") or w["id"].rsplit("/", 1)[-1]
        opens = [f"{u} [{v}]" for u, v, _, oa in _copies(w) if oa == "open"]
        print(f"- {w.get('publication_year')} · {_work_kind(w)} · cited {w.get('cited_by_count', 0)} · {venue} · {doi}\n"
              f"  {w['display_name']}\n  open copy: {opens[0] if opens else 'none listed'}")


# ---------- data scripts (statistics through a Python library: sistat, wbgapi, sdmx1, …) ----------

_DEPS = re.compile(r"^# /// script$(.*?)^# ///$", re.S | re.M)


def _script_deps(text: str) -> list[str] | None:
    block = _DEPS.search(text)
    if not block:
        return None
    body = "\n".join(ln[2:] if ln.startswith("# ") else ln.lstrip("#") for ln in block.group(1).splitlines())
    m = re.search(r"dependencies\s*=\s*\[(.*?)\]", body, re.S)
    return re.findall(r"[\"']([^\"']+)[\"']", m.group(1)) if m else []


def _run_data_script(script: Path | str) -> tuple[Meta, str]:
    """Run a PEP 723 script with uv; its last stdout line is {"title", "url", "rows": [{col: value}, …]}."""
    r = subprocess.run(["uv", "run", "--quiet", "--script", str(script)], capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"script failed: {(r.stderr or r.stdout).strip()[-600:]}")
    last = next((ln for ln in reversed(r.stdout.splitlines()) if ln.strip()), "")
    try:
        out = json.loads(last)
    except json.JSONDecodeError as e:
        raise RuntimeError("the script's last line of output is not JSON: end it with "
                           "print(json.dumps({'title': …, 'url': …, 'rows': rows}, ensure_ascii=False))") from e
    rows = out.get("rows") if isinstance(out, dict) else None
    if not rows or not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise RuntimeError("the JSON needs 'rows': a non-empty list of objects, one per data row")
    if not str(out.get("url", "")).startswith("http"):
        raise RuntimeError("the JSON needs 'url': the dataset's public page or API query URL (http…)")
    return out, last


def _data_cell(value: Any) -> str:  # Any: a cell of a data script's JSON row
    if value is None or (isinstance(value, float) and value != value):
        return ""
    return format(value, "g") if isinstance(value, float) and value.is_integer() and abs(value) < 1e15 else str(value)


def _data_rows(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Records -> header line + one self-describing paragraph per row, as pxweb fetch writes them."""
    head = list(dict.fromkeys(k for row in rows for k in row))
    return [" | ".join(head)] + [" | ".join(f"{k}: {_data_cell(row.get(k))}" for k in head) for row in rows]


def cmd_data(a: argparse.Namespace) -> None:
    """Runs the `data` command: runs a user's dependency-pinned data script and caches its output as a source."""
    folder, script = Path(a.folder), Path(a.script).resolve()
    if not script.exists():
        sys.exit(f"no script {a.script}")
    text = script.read_text(encoding="utf-8")
    deps = _script_deps(text)
    if deps is None:
        sys.exit("the script needs a `# /// script` block listing its dependencies (see reference/statistics.md)")
    loose = [d for d in deps if "==" not in d]
    if loose:
        sys.exit(f"pin every dependency to an exact version, so the Audit re-runs the same code: {', '.join(loose)}")
    dest = folder / "evidence" / "files" / "data"
    dest.mkdir(parents=True, exist_ok=True)
    kept = dest / script.name
    if kept.resolve() != script:
        if kept.exists() and kept.read_text(encoding="utf-8") != text:
            sys.exit(f"{kept.relative_to(folder)} exists with other code: rename your script")
        kept.write_text(text, encoding="utf-8")
    txt, meta = kept.with_suffix(".txt"), kept.with_suffix(".json")
    if txt.exists() and meta.exists() and not a.refresh and \
            json.loads(meta.read_text(encoding="utf-8")).get("script_sha256") == hashlib.sha256(text.encode()).hexdigest():
        info = json.loads(meta.read_text(encoding="utf-8"))
    else:
        try:
            out, raw = _run_data_script(kept)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            print(f"FAILED: {e}")
            sys.exit(1)
        paras = _data_rows(out["rows"])
        txt.write_text("\n".join(paras) + "\n", encoding="utf-8")
        info = {"url": out["url"], "fetched": datetime.date.today().isoformat(), "content_type": "application/json",
                "kind": "data", "title": out.get("title", ""), "script": str(kept.relative_to(folder)),
                "script_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "sha256": hashlib.sha256(raw.encode()).hexdigest(), "bytes": len(raw.encode()),
                "paragraphs": len(paras), "tls_unverified": False}
        meta.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"cached: {txt.relative_to(folder)}  [data, {info['paragraphs'] - 1} rows]  {info['title']}  <{info['url']}>")
    lines = txt.read_text(encoding="utf-8").splitlines()
    for i, ln in enumerate(lines[:a.max + 1], 1):
        print(f"L{i}: {ln[:300]}")
    if len(lines) > a.max + 1:
        print(f"… {len(lines) - a.max - 1} more rows; read them with show, or narrow the selection.")


def cmd_search(a: argparse.Namespace) -> None:
    """Runs the `search` command: prints the paragraphs of a cached source that contain the keywords."""
    _, lines = load_lines(a.file)
    print_hits(lines, a.keywords, a.max)


def parse_range(r: str, n: int) -> tuple[int, int]:
    """Returns the first and last paragraph numbers of an `A-B` (or single number) range within `n` paragraphs; exits when it is malformed or out of bounds."""
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", r)
    if not m:
        sys.exit(f"bad range {r!r}; use A-B")
    s, e = int(m.group(1)), int(m.group(2) or m.group(1))
    if not (1 <= s <= e <= n):
        sys.exit(f"range {r} outside 1-{n}")
    return s, e


def cmd_show(a: argparse.Namespace) -> None:
    """Runs the `show` command: prints a range of paragraphs from a cached source, capped at `SHOW_MAX_LINES`."""
    _, lines = load_lines(a.file)
    s, e = parse_range(a.range, len(lines))
    if e - s + 1 > SHOW_MAX_LINES:
        e = s + SHOW_MAX_LINES - 1
        print(f"(capped at {SHOW_MAX_LINES} paragraphs: {s}-{e})")
    total = 0
    for i in range(s, e + 1):
        out = f"L{i}: {lines[i - 1]}"
        total += len(out)
        if total > SHOW_MAX_CHARS:
            print(f"(stopped at L{i - 1}: output cap reached; show a narrower range)")
            break
        print(out)


def _trim(text: str, *, start_at: str | None = None, end_after: str | None = None) -> str:
    if start_at:
        p = text.find(start_at)
        if p < 0:
            sys.exit(f"--from text not found in first paragraph of the range: {start_at!r}")
        text = text[p:]
    if end_after:
        p = text.rfind(end_after)
        if p < 0:
            sys.exit(f"--to text not found in last paragraph of the range: {end_after!r}")
        text = text[:p + len(end_after)]
    return text


def cmd_quote(a: argparse.Namespace) -> None:
    """Runs the `quote` command: writes an Evidence file quoting a range of paragraphs from a cached source."""
    folder = Path(a.folder)
    path, lines = load_lines(a.file)
    s, e = parse_range(a.range, len(lines))
    out = folder / "evidence" / f"{a.id}.md"
    if out.exists() and not a.force:
        sys.exit(f"{out} exists; pick the next free ID (or --force to overwrite your own file)")
    quote_paras = lines[s - 1:e]
    quote_paras[0] = _trim(quote_paras[0], start_at=a.start_at)
    quote_paras[-1] = _trim(quote_paras[-1], end_after=a.end_after)
    before = lines[max(0, s - 1 - a.context):s - 1]
    after = lines[e:e + a.context]
    meta_file = path.with_suffix(".json")
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    rel = str(path.relative_to(folder)) if path.is_relative_to(folder) else str(path)
    url = a.url or meta.get("url") or rel
    accessed = meta.get("archived") or meta.get("fetched") or datetime.date.today().isoformat()
    snapshot, queued = (_known_snapshot(meta) if url == meta.get("url") else None), None
    if not snapshot and url == meta.get("url") and _archiving() and _is_web_page(folder, meta_file, meta):
        try:
            snapshot = _save_snapshot(meta_file, meta)
        except Exception as err:  # noqa: BLE001 - Save Page Now is rate-limited; the quote stands without it
            queued = f"{type(err).__name__}: {str(err)[:80]}"

    def bq(paras: Sequence[str]) -> str:
        return "\n>\n".join(f"> {p}" for p in paras) if paras else "> (none: quote is at the edge of the source)"

    parts = [
        "---",
        f"id: {a.id}",
        f"added_by: {a.added_by}",
        f"stage: {a.stage}",
        f"url: {url}",
        f"accessed: {accessed}",
        f"title: {a.title}",
        f"author: {a.author}",
        f"publisher: {a.publisher}",
        f"published: {a.published}",
        f"language: {a.language}",
        f"source_file: {rel}",
        f"source_lines: {s}-{e}",
        *([f"archive_url: {snapshot}"] if snapshot else []),
        "---",
        "",
        "## Quote",
        "",
        bq(quote_paras),
        "",
    ]
    if a.translation:
        parts += ["## Translation", "", f"> {a.translation}", ""]
    parts += [
        "## Context",
        "",
        "Before:",
        "",
        bq(before),
        "",
        "After:",
        "",
        bq(after),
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
    out.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote evidence/{a.id}.md ({len(' '.join(quote_paras))} chars quoted from {rel} L{s}-{e})")
    if queued:
        print(f"note: no archive snapshot yet ({queued}); `evidence.py archive <folder>` retries it later.")


ARCHIVE_PAUSE = 6  # seconds between Save Page Now requests: anonymous use is limited to a few a minute


def cmd_archive(a: argparse.Namespace) -> None:
    """Snapshot every quoted web page that has none yet, and record it as archive_url in its Evidence."""
    if not _archiving():
        sys.exit("EVIDENCE_ARCHIVE is off: set EVIDENCE_ARCHIVE=1 to send quoted URLs to the Wayback Machine.")
    folder = Path(a.folder)
    waiting: dict[Path, list[Path]] = {}  # source metadata file -> Evidence files that quote it without a snapshot
    for f in sorted((folder / "evidence").glob("E-*.md")):
        fm = _front(f.read_text(encoding="utf-8"))
        if fm.get("archive_url") or not fm.get("source_file"):
            continue
        meta_file = (folder / fm["source_file"]).with_suffix(".json")
        if meta_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if _is_web_page(folder, meta_file, meta) and fm.get("url") == meta["url"]:
                waiting.setdefault(meta_file, []).append(f)
    saved = failed = 0
    for n, (meta_file, evs) in enumerate(waiting.items()):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        snapshot = _known_snapshot(meta)
        if not snapshot:
            if n:
                time.sleep(ARCHIVE_PAUSE)
            try:
                snapshot = _save_snapshot(meta_file, meta)
            except Exception as e:  # noqa: BLE001
                failed += len(evs)
                print(f"FAILED {meta['url']}: {type(e).__name__}: {str(e)[:80]} ({', '.join(f.stem for f in evs)})")
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                    print("→ Save Page Now is rate-limiting: run archive again in a few minutes.")
                    break
                continue
        for f in evs:
            text = f.read_text(encoding="utf-8")
            f.write_text(re.sub(r"\A(---\n.*?\n)(---\n)", lambda m: f"{m[1]}archive_url: {snapshot}\n{m[2]}",  # noqa: B023 - called at once, within this iteration
                                text, count=1, flags=re.S), encoding="utf-8")
            saved += 1
        print(f"{snapshot}  {', '.join(f.stem for f in evs)}")
    left = sum(map(len, waiting.values())) - saved
    print(f"{saved} Evidence given a snapshot" + (f", {left} still waiting" if left else "") + ".")


# ---------- calc: arithmetic over Evidence ----------

OPERAND = r"(E-(?:PRIMARY|USER|PRO|CON)(?:-[A-Z])?-\d{3}):(\d+(?:\.\d+)?)"
CALC_OPERAND = re.compile(rf"\b{OPERAND}\b")
CALC_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
            ast.Pow: operator.pow}


def _calc_eval(node: ast.AST, expr: str, operands: Sequence[tuple[str, str]], constants: list[str]) -> decimal.Decimal:
    """The value of a calc formula's syntax tree; collects each constant's text into constants, or ValueError."""
    if isinstance(node, ast.BinOp) and type(node.op) in CALC_OPS:
        left, right = _calc_eval(node.left, expr, operands, constants), _calc_eval(node.right, expr, operands, constants)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("exponent above 100")
        try:
            return CALC_OPS[type(node.op)](left, right)
        except (ZeroDivisionError, decimal.InvalidOperation):
            raise ValueError("division by zero") from None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _calc_eval(node.operand, expr, operands, constants)
        return -v if isinstance(node.op, ast.USub) else v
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

    def placeholder(m: re.Match[str]) -> str:
        operands.append((m[1], m[2]))
        return f"_v{len(operands) - 1}"
    expr = CALC_OPERAND.sub(placeholder, formula.replace("×", "*").replace("÷", "/").replace("−", "-"))
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ValueError(f"not a formula: {e.msg}") from None
    constants: list[str] = []

    with decimal.localcontext() as ctx:
        ctx.prec = 28
        result = _calc_eval(tree.body, expr, operands, constants)
    if not operands:
        raise ValueError("the formula uses no Evidence: write each input as <Evidence ID>:<number>")
    shown = re.sub(r"_v(\d+)", lambda m: operands[int(m[1])][1], expr)
    return result, operands, constants, shown


def _calc_fmt(d: decimal.Decimal) -> str:
    """A result to 6 significant digits, never fewer than its whole part."""
    q = d.quantize(decimal.Decimal(1).scaleb(min(0, d.adjusted() - 5)), rounding=decimal.ROUND_HALF_UP)
    s = format(q, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


AT_WINDOW = 200  # how near an --at phrase must stand to its number, in characters either side


def _calc_at(specs: Iterable[str]) -> dict[tuple[str, str], list[str]]:
    """--at "E-ID:value=phrase" options (or the at: line of a calc) → {(id, value): [phrase, …]}. An input used
    twice for two passages with the same number gets one phrase for each."""
    out: dict[tuple[str, str], list[str]] = {}
    for spec in specs:
        m = re.fullmatch(rf"\s*{OPERAND}\s*=\s*(.+?)\s*", spec)
        if not m or "|" in m[3]:
            raise ValueError(f"--at {spec!r}: write it as <Evidence ID>:<number>=<words next to the number>, without '|'")
        out.setdefault((m[1], m[2]), []).append(m[3])
    return out


def _calc_passages(text: str, value: decimal.Decimal, phrase: str | None = None) -> list[str]:
    """The passages of an Evidence file's text where the value stands, nearest to the phrase first (only those
    within AT_WINDOW)."""
    import numcheck
    hits = []
    words = re.compile(r"\s+".join(map(re.escape, phrase.split())), re.I) if phrase else None
    for name in ("Quote", "Context"):
        body = numcheck.read_blockquote_section(text, name)
        spots = [(m.start(), m.end()) for m in words.finditer(body)] if words else []
        for n in numcheck.find_numbers(body, quantities_only=False):
            if not any(abs(pv) == value or abs(pv) * n.scale == value for pv, _ in n.values):
                continue
            # 0 when the phrase contains the number, else how far the number stands from the phrase
            dist = min((0 if a <= n.start < b else min(abs(a - n.start), abs(b - n.start)) for a, b in spots),
                       default=None) if words else 0
            if dist is None or dist > AT_WINDOW + len(phrase or ""):
                continue
            hits.append((dist, f"{name}: …{body[max(0, n.start - 70):n.start + len(n.text) + 50].strip()}…"))
    return [h for _, h in sorted(hits, key=lambda h: h[0])]


def _calc_inputs(folder: Path, operands: Sequence[tuple[str, str]],
                 *, at: Mapping[tuple[str, str], list[str]] | None = None,
                 strict: bool = False) -> tuple[list[tuple[str, str, str]], list[str]]:
    """For each distinct operand, the passage of that Evidence's Quote or Context where its value stands, or a
    problem. at maps (id, value) to words that stand next to the number, to pick its passage. With strict (when
    a calc is written), a value that stands in more than one passage needs those words."""
    at = at or {}
    found: list[tuple[str, str, str]] = []
    problems: list[str] = []
    for eid, val in dict.fromkeys(operands):
        p = folder / "evidence" / f"{eid}.md"
        if not p.exists():
            problems.append(f"{eid} does not exist")
            continue
        text = p.read_text(encoding="utf-8")
        if re.search(r"^- Result:\s*failed", text, re.M | re.I):
            problems.append(f"{eid} failed the Audit")
        v = decimal.Decimal(val)

        phrases = at.get((eid, val))
        if phrases:
            for phrase in phrases:
                hits = _calc_passages(text, v, phrase)
                if hits:
                    found.append((eid, val, hits[0]))
                else:
                    problems.append(f"{val} is not in the Quote or Context of {eid} near {phrase!r}")
            continue
        hits = _calc_passages(text, v)
        if not hits:
            problems.append(f"{val} is not in the Quote or Context of {eid}")
        elif strict and len(hits) > 1:
            shown = "; ".join(hits[:3])
            problems.append(f"{val} stands in {len(hits)} places in {eid} ({shown}{'; …' if len(hits) > 3 else ''}): "
                            f"pick its passage with --at \"{eid}:{val}=<words next to it>\"")
        else:
            found.append((eid, val, hits[0]))
    unused = [f"{e}:{v}" for e, v in at if (e, v) not in operands]
    if unused:
        problems.append(f"--at names {', '.join(unused)}, which the formula does not use")
    return found, problems


def cmd_calc(a: argparse.Namespace) -> None:
    """Runs the `calc` command: writes an Evidence file holding a calculation from cited Evidence figures and its result."""
    folder = Path(a.folder)
    out = folder / "evidence" / f"{a.id}.md"
    if out.exists() and not a.force:
        sys.exit(f"{out} exists; pick the next free ID (or --force to overwrite your own file)")
    try:
        result, operands, constants, shown = _calc_result(a.formula)
    except ValueError as e:
        sys.exit(f"FAILED: {e}")
    try:
        at = _calc_at(a.at)
    except ValueError as e:
        sys.exit(f"FAILED: {e}")
    found, problems = _calc_inputs(folder, operands, at=at, strict=True)
    if problems:
        sys.exit("FAILED: " + "; ".join(problems) + ". Copy each input from its Evidence as a plain decimal "
                 "(36,83 % → 36.83; 1.195 mio → 1195), or quote the Evidence that states it first.")
    res = _calc_fmt(result)
    today = datetime.date.today().isoformat()
    inputs = list(dict.fromkeys(e for e, _ in operands))
    parts = [
        "---", f"id: {a.id}", f"added_by: {a.added_by}", f"stage: {a.stage}", "kind: calc",
        f"url: evidence/{a.id}.md", f"accessed: {today}", f"title: {a.title}", f"author: {a.added_by}",
        "publisher: evidence.py calc", f"published: {today}", "language: n/a",
        f"formula: {a.formula}", f"inputs: {', '.join(inputs)}",
        *([f"at: {' | '.join(f'{e}:{v}={w}' for (e, v), ws in at.items() for w in ws)}"] if at else []),
        f"result: {res}", "---", "",
        "## Quote", "", f"> {shown} = {res}", "", "## Inputs", "",
        f"Method: {a.method}", "",
        *[f"- {val} from {eid} ({hit})" for eid, val, hit in found],
        *([f"- Constants: {', '.join(dict.fromkeys(constants))}"] if constants else []), "",
        "## Audit", "", "- Quote found:", "- Supports:", "- Cherry-picked:", "- Source Tier:",
        "- Funder/affiliation:", "- Notes:", "",
    ]
    out.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote evidence/{a.id}.md: {shown} = {res}")


def _calc_verify(folder: Path, fm: Mapping[str, str]) -> str:
    """recomputed | differs: … | input: … for a calc Evidence file."""
    try:
        result, operands, _, _ = _calc_result(fm.get("formula", ""))
    except ValueError as e:
        return f"formula: {e}"
    try:
        at = _calc_at(fm["at"].split(" | ") if fm.get("at") else [])
    except ValueError as e:
        return f"at: {e}"
    _, problems = _calc_inputs(folder, operands, at=at)
    if problems:
        return "input: " + "; ".join(problems)
    res = _calc_fmt(result)
    return "recomputed" if res == fm.get("result") else f"differs: now {res}, file says {fm.get('result')}"


def _section(text: str, name: str) -> str:
    m = re.search(rf"^## {name}\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not m:
        return ""
    return " ".join(ln.lstrip(">").strip() for ln in m.group(1).splitlines() if ln.startswith(">"))


def _front(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    for ln in (m.group(1).splitlines() if m else []):
        if ":" in ln:
            k, v = ln.split(":", 1)
            out[k.strip()] = re.sub(r"\s+#\s.*$", "", v).strip()
    return out


def _live_paras(folder: Path, url: str, pq: Meta | None, pscript: str | None,
                rendered: bool) -> tuple[list[str] | Exception, list[str], str | None]:
    """(paragraphs, notes, sha256 of the downloaded bytes) for the live source, or (the exception, [], None).

    The hash is given only for a plain download, the one case where the cache stores the same bytes."""
    try:
        with tempfile.TemporaryDirectory() as td:
            if pscript:
                return _data_rows(_run_data_script(folder / pscript)[0]["rows"]), ["re-ran script"], None
            if pq:
                raw, ctype = _px_json(url, body=pq)
                return _px_rows(raw, ctype), ["re-queried"], None
            if rendered:
                raw, ctype, _ = _render(url)
                return to_paragraphs(raw, ctype, td)[0], ["re-rendered"], None
            raw, ctype, insecure = _get(url)
            return (to_paragraphs(raw, ctype, td)[0], ["TLS unverified"] if insecure else [],
                    hashlib.sha256(raw).hexdigest())
    except Exception as e:  # noqa: BLE001
        return e, [], None


def _site_down(err: Exception) -> bool:
    """The site failed to answer (connection, DNS, timeout, TLS, server error, blocked), as opposed to a page it
    says is gone (404, 410): an old snapshot must not vouch for a page its publisher removed."""
    return not (isinstance(err, urllib.error.HTTPError) and err.code in (404, 410))


def _archived_paras(url: str, snapshot_url: str | None) -> tuple[list[str] | Exception, str | None]:
    """(paragraphs, snapshot URL) of the given snapshot, or else of the latest one, or (the exception, None)."""
    try:
        snapshot_url = snapshot_url or _latest_snapshot(url)
        if not snapshot_url:
            raise LookupError("no archived copy")
        raw, ctype, _ = _get_snapshot(snapshot_url)
        with tempfile.TemporaryDirectory() as td:
            return to_paragraphs(raw, ctype, td)[0], snapshot_url
    except Exception as e:  # noqa: BLE001
        return e, None


def cmd_verify(a: argparse.Namespace) -> None:
    """Runs the `verify` command: prints a table checking each Evidence quote against its cached copy and its live source."""
    folder = Path(a.folder)
    files = sorted((folder / "evidence").glob("E-*.md"))
    if a.ids:
        want = set(a.ids)
        files = [f for f in files if f.stem in want]
    print("| Evidence | cached copy | live source | note |\n|---|---|---|---|")
    sources: dict[tuple[str, str | None, str, bool], tuple[list[str] | Exception, list[str], str | None]] = {}
    archived: dict[tuple[str, str | None], tuple[list[str] | Exception, str | None]] = {}
    for f in files:
        text = f.read_text(encoding="utf-8")
        fm, quote = _front(text), _section(text, "Quote")
        if not quote:
            print(f"| {f.stem} | no quote | — | Quote section empty |")
            continue
        if fm.get("kind") == "calc":
            print(f"| {f.stem} | {_calc_verify(folder, fm)} | — | calc: {fm.get('formula', '')} |")
            continue
        url, note = fm.get("url", ""), []
        cached = "—"
        src = fm.get("source_file")
        local = src or (url if url and not url.startswith("http") else "")
        if local:
            p = folder / local
            if p.exists():
                _, lines = load_lines(p)
                cached = match_quality(quote, normalize_text(" ".join(lines)))
            else:
                cached = "file missing"
        live = "—"
        if url.startswith("http") and (a.live or not local):
            rendered = src is not None and src.endswith("-rendered.txt")
            pmeta = (folder / src).with_suffix(".json") if src else None
            pinfo = json.loads(pmeta.read_text(encoding="utf-8")) if pmeta and pmeta.exists() else {}
            pq, pscript = pinfo.get("post_query"), pinfo.get("script")
            key = (url, pscript, json.dumps(pq, sort_keys=True), rendered)
            if key not in sources:  # many Evidence quote one source: download it once per run
                sources[key] = _live_paras(folder, url, pq, pscript, rendered)
            paras, how, sha = sources[key]
            if isinstance(paras, Exception) and _site_down(paras) and not (pq or pscript or rendered):
                # a plain web page whose site is down: check the Wayback Machine (a removed page, 404/410, is not)
                akey = (url, fm.get("archive_url"))
                if akey not in archived:
                    archived[akey] = _archived_paras(url, fm.get("archive_url"))
                apara, snap = archived[akey]
                note.append(f"live: {type(paras).__name__}: {str(paras)[:60]}")
                if isinstance(apara, Exception):
                    live = "unreachable"
                    note.append(f"archive: {type(apara).__name__}: {str(apara)[:60]}")
                else:
                    live = f"archived {_snapshot_date(snap)}: {match_quality(quote, normalize_text(' '.join(apara)))}"
                    note.append(f"archive: {snap}")
            elif isinstance(paras, Exception):
                live = "unreachable"
                note.append(f"{type(paras).__name__}: {str(paras)[:60]}")
            elif sha and sha == pinfo.get("sha256"):
                # the same bytes the quote was cut from: a text match would only test the extraction again
                live = "unchanged"
                note += how
            else:
                live = match_quality(quote, normalize_text(" ".join(paras)))
                note += how
        print(f"| {f.stem} | {cached} | {live} | {'; '.join(note)} |")


def cmd_numbers(a: argparse.Namespace) -> None:
    """Advisory NUMBER check of case files: exit 0 whatever it finds, non-zero only for a missing file."""
    import ledger
    import numcheck
    evdir = Path(a.folder) / "evidence"
    for f in map(Path, a.files):
        if not f.is_file():
            sys.exit(f"{f}: no such case file")
    for f in map(Path, a.files):
        lines = f.read_text(encoding="utf-8").splitlines()
        blocks: list[tuple[int, list[str], int]] = []
        cur: tuple[int, list[str]] | None = None  # (header line index, header Evidence IDs, body end)
        for i, ln in enumerate(lines):
            m = ledger.CLAIM_RE.match(ln) or ledger.RESP_RE.match(ln)
            if m or ln.startswith("##"):
                if cur:
                    blocks.append((*cur, i))
                cur = (i, ledger.ID_RE.findall(ln)) if m else None
        if cur:
            blocks.append((*cur, len(lines)))
        for i, hids, end in blocks:
            body = "\n".join(lines[i + 1:end])
            ids = list(dict.fromkeys(hids + [x or y for x, y in numcheck.LINK_RE.findall(body)]))
            if ids:
                for p in numcheck.check_prose(body, f.name, evdir, extra_ids=ids, first_line=i + 2):
                    print(p)


def cmd_lawdiff(a: argparse.Namespace) -> None:
    """Cache a bill's amending articles on one act, each lined up with the consolidated law's article before and
    after the change, in evidence/files/lawdiff/<law>-<bill>.txt (with a .json beside it, so quote and verify read
    it like any cached file). An amending article lawdiff.py can't apply is shown as both full texts."""
    import lawdiff
    folder = Path(a.folder)
    bill_path, bill_lines = load_lines(a.bill)
    law_path, law_lines = load_lines(a.law)

    def meta(p: Path) -> dict[str, Any]:
        p = p.with_suffix(".json")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def rel(p: Path) -> str:
        return os.path.relpath(p.resolve(), folder.resolve())

    bmeta, lmeta = meta(bill_path), meta(law_path)
    law_abbr = lawdiff.abbreviation(lmeta.get("title", ""), law_lines) or law_path.stem
    bill_abbr = lawdiff.abbreviation(bmeta.get("title", ""), bill_lines) or bill_path.stem
    law = lawdiff.law_articles(law_lines)
    name = lawdiff.act_name(lmeta.get("title", "")) or lawdiff.act_name(
        next((ln for ln in law_lines if lawdiff.act_name(ln)), ""))
    section = lawdiff.act_section(lawdiff.bill_articles(bill_lines), name, wanted=a.articles)
    if not section:
        sys.exit(f"no article of the bill cites the act '{name}' as 'V Zakonu {name} (Uradni list …)': "
                 "name the amending articles with --articles")
    law_url, bill_url = lmeta.get("url", str(law_path)), bmeta.get("url", str(bill_path))
    out_lines = [f"{law_abbr} as amended by {bill_abbr}, article by article. The text in force is the consolidated "
                 f"text ({law_url}); the amended text is worked out by evidence.py lawdiff from the bill ({bill_url}), "
                 "so quote it together with the amending article from the bill."]
    report: list[str] = []
    parsed = 0
    for num, body in section:
        by = f"{num} člen {bill_abbr}"
        try:
            changes = lawdiff.apply_amendment(body, law)
        except lawdiff.Unparsed as e:
            target = lawdiff.amended_article(body)
            out_lines += [f"== {target} člen {law_abbr}, amended by {by}: unparsed ({e})",
                          f"current article: {target} člen {law_abbr} in force",
                          lawdiff.render_article(target, law[target]["title"], law[target]["paras"]) if target in law
                          else "(not in the consolidated text)",
                          f"amending article: {by}", f"{num} člen {lawdiff.one_line(body)}"]
            report.append(f"{target} člen: unparsed (by {num} člen): {e}")
            continue
        parsed += 1
        for target, (before, after) in changes.items():
            how = "added" if before is None else "amended"
            out_lines += [f"== {target} člen {law_abbr}, {how} by {by}: parsed",
                          f"before: {target} člen {law_abbr} in force",
                          lawdiff.render_article(target, *before) if before else "(none: a new article)",
                          f"after: {target} člen {law_abbr} as amended by {by}, worked out by lawdiff",
                          lawdiff.render_article(target, *after) if after else "(deleted)"]
            report.append(f"{target} člen: parsed (by {num} člen)")
    dest = folder / "evidence" / "files" / "lawdiff"
    dest.mkdir(parents=True, exist_ok=True)
    txt = dest / (re.sub(r"[^A-Za-z0-9čšžČŠŽ.-]+", "-", f"{law_abbr}-{bill_abbr}") + ".txt")
    txt.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    info = {"url": law_url, "bill_url": bill_url, "law_file": rel(law_path), "bill_file": rel(bill_path),
            "fetched": lmeta.get("fetched") or datetime.date.today().isoformat(), "kind": "lawdiff",
            "title": f"{law_abbr} as amended by {bill_abbr}", "paragraphs": len(out_lines),
            "amending_articles": len(section), "parsed": parsed}
    txt.with_suffix(".json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"cached: {txt.relative_to(folder)}  [{parsed} of {len(section)} amending articles parsed]")
    for r in report:
        print(r)
    if parsed < len(section):
        print("An unparsed article is shown as both full texts: the article in force and the amending article.")


def main() -> None:
    """Parses the command line and runs the chosen evidence command."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("fetch", help="download a URL into the debate's cache and search it", description="download a URL into the debate's cache and search it")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("url", help="address of the page or file to download")
    p.add_argument("keywords", nargs="*", help="words to search the text for (optional)")
    p.add_argument("--refresh", action="store_true", help="re-download even if cached")
    p.add_argument("--max", type=int, default=8, help="max hits per keyword (default 8)")
    p.add_argument("--render", action="store_true", help="load the page in headless Chromium (JavaScript sites)")
    p.add_argument("--archive", action="store_true", help="the latest Wayback Machine snapshot instead (site down)")
    p.set_defaults(fn=cmd_fetch)
    p = sub.add_parser("import", help="extract the text of a user-supplied file into evidence/files/user-<name>.txt", description="extract the text of a user-supplied file into evidence/files/user-<name>.txt")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("file", help="the original, normally in the project's sources/ folder")
    p.add_argument("--name", required=True, help="short slug for the cached text (user- is prefixed)")
    p.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    p.set_defaults(fn=cmd_import)
    p = sub.add_parser("sources", help="list sources already cached in evidence/files/", description="list sources already cached in evidence/files/")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("keywords", nargs="*", help="words to search the text for (optional)")
    p.set_defaults(fn=cmd_sources)

    p = sub.add_parser("pxweb", help="statistical tables via the PxWeb API (SiStat by default)", description="statistical tables via the PxWeb API (SiStat by default)")
    p.add_argument("action", choices=["search", "meta", "fetch"], help="search tables, show a table's metadata, or fetch its rows")
    p.add_argument("args", nargs="*", help="search: words | meta: table [CODE [keyword]] | fetch: table CODE=v1,v2 …")
    p.add_argument("--folder", help="debate folder (fetch only)")
    p.add_argument("--base", default=PXWEB_BASE, help=f"PxWeb API base (default {PXWEB_BASE})")
    p.add_argument("--max", type=int, default=20, help="tables or rows to print (default 20)")
    p.add_argument("--refresh", action="store_true", help="re-download even if cached")
    p.set_defaults(fn=cmd_pxweb)

    p = sub.add_parser("papers", help="find research papers in OpenAlex, or look one up by DOI", description="find research papers in OpenAlex, or look one up by DOI")
    p.add_argument("words", nargs="*", help="search words, or one DOI / OpenAlex id for the paper's details")
    p.add_argument("--check", action="store_true", help="only say whether OPENALEX_API_KEY is set")
    p.add_argument("--since", type=int, metavar="YEAR", help="published in this year or later")
    p.add_argument("--reviews", action="store_true", help="only reviews: a review, meta-analysis, meta-regression, survey or synthesis in the title")
    p.add_argument("--open", action="store_true", help="only papers with an open-access copy")
    p.add_argument("--max", type=int, default=10, help="papers to list (default 10)")
    p.set_defaults(fn=cmd_papers)

    p = sub.add_parser("data", help="run a pinned stats script (sistat, wbgapi, sdmx1 …) and cache its rows as text", description="run a pinned stats script (sistat, wbgapi, sdmx1 …) and cache its rows as text")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("script", help="PEP 723 script; its last output line is JSON {title, url, rows}")
    p.add_argument("--max", type=int, default=20, help="rows to print (default 20)")
    p.add_argument("--refresh", action="store_true", help="re-run even if the script is unchanged")
    p.set_defaults(fn=cmd_data)

    p = sub.add_parser("search", help="keyword hits in a cached/local file", description="keyword hits in a cached/local file")
    p.add_argument("file", help="cached .txt (or local .pdf/.txt) file to read")
    p.add_argument("keywords", nargs="+", help="words to search the file for")
    p.add_argument("--max", type=int, default=8, help="max hits per keyword (default 8)")
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("show", help="print paragraphs A-B of a cached/local file", description="print paragraphs A-B of a cached/local file")
    p.add_argument("file", help="cached .txt (or local .pdf/.txt) file to read")
    p.add_argument("range", help="paragraph range A-B, e.g. 12-15")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("quote", help="write an Evidence file quoting paragraphs A-B verbatim", description="write an Evidence file quoting paragraphs A-B verbatim")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("file", help="cached .txt (or local .pdf/.txt) the quote comes from")
    p.add_argument("range", help="paragraph range A-B of the quote")
    p.add_argument("--id", required=True, help="the new Evidence id, e.g. E-CON-B-040")
    p.add_argument("--added-by", required=True, help="who adds the Evidence (the debater's name)")
    p.add_argument("--stage", required=True, help="the debate stage in which the Evidence is added")
    p.add_argument("--title", required=True, help="title of the source")
    p.add_argument("--author", default="unknown", help="author of the source (default unknown)")
    p.add_argument("--publisher", required=True, help="publisher of the source")
    p.add_argument("--published", default="unknown", help="publication date of the source (default unknown)")
    p.add_argument("--language", required=True, help="language of the source text, e.g. sl or en")
    p.add_argument("--from", dest="start_at", help="start the quote at this exact text within paragraph A")
    p.add_argument("--to", dest="end_after", help="end the quote after this exact text within paragraph B")
    p.add_argument("--context", type=int, default=1, help="paragraphs of context before and after (default 1)")
    p.add_argument("--translation", help="translation of the quote into the Report language")
    p.add_argument("--url", help="override the source URL (default: from the cache metadata)")
    p.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    p.set_defaults(fn=cmd_quote)

    p = sub.add_parser("calc", help="write an Evidence file that computes a number from numbers in other Evidence", description="write an Evidence file that computes a number from numbers in other Evidence")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("formula", help='e.g. "E-CON-B-040:5159.12 / (1 - E-PRO-B-046:36.83 / 100)"')
    p.add_argument("--id", required=True, help="the new Evidence id, e.g. E-CON-B-040")
    p.add_argument("--added-by", required=True, help="who adds the Evidence (the debater's name)")
    p.add_argument("--stage", required=True, help="the debate stage in which the Evidence is added")
    p.add_argument("--title", required=True, help="what the result is, e.g. 'Gross wage at which the cap starts, EUR a month'")
    p.add_argument("--method", required=True, help="one or two sentences: what each input is, and why the formula combines them so")
    p.add_argument("--at", action="append", default=[], metavar="ID:VALUE=WORDS",
                   help="words that stand next to an input's number in its Evidence, to pick the passage when the "
                        "number stands in more than one place (repeatable)")
    p.add_argument("--force", action="store_true", help="overwrite an existing Evidence file or cached text with the same name")
    p.set_defaults(fn=cmd_calc)

    p = sub.add_parser("numbers", help="advisory: numbers in case-file Claims and responses that their Evidence does not state", description="advisory: numbers in case-file Claims and responses that their Evidence does not state")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("files", nargs="+", help="case files, as given")
    p.set_defaults(fn=cmd_numbers)
    p = sub.add_parser("lawdiff", help="line up a bill's amending articles with the consolidated law, before and after", description="line up a bill's amending articles with the consolidated law, before and after")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("bill", help="cached text of the bill (or amending act)")
    p.add_argument("law", help="cached text of the consolidated law it amends (PIS, reference/sites.md)")
    p.add_argument("--articles", help="the bill's amending articles to use, e.g. 15,16,17 (default: the act's section)")
    p.set_defaults(fn=cmd_lawdiff)

    p = sub.add_parser("archive", help="snapshot quoted web pages in the Wayback Machine (needs EVIDENCE_ARCHIVE=1)", description="snapshot quoted web pages in the Wayback Machine (needs EVIDENCE_ARCHIVE=1)")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.set_defaults(fn=cmd_archive)

    p = sub.add_parser("verify", help="check Evidence quotes against cached and/or live sources", description="check Evidence quotes against cached and/or live sources")
    p.add_argument("folder", help="the debate folder (the one holding evidence/)")
    p.add_argument("ids", nargs="*", help="Evidence ids to check (default: all in the folder)")
    p.add_argument("--live", action="store_true", help="also re-download every http source")
    p.set_defaults(fn=cmd_verify)

    a = ap.parse_args()
    if getattr(a, "folder", None):
        a.folder = str(work_dir(a.folder))
    a.fn(a)


if __name__ == "__main__":
    main()
