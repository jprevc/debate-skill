"""The Wayback Machine in evidence.py: verify --live falls back to an archived copy when a site is down,
fetch --archive caches the latest snapshot, and quote records a snapshot (Save Page Now) when EVIDENCE_ARCHIVE is on.
The archive is a fake: no test touches the network.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import contextlib
import gzip
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Self
from unittest import mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import evidence  # noqa: E402

URL = "https://fs-rs.si/porocilo.html"
PAGE = b"<html><body><p>Intro.</p><p>The total static effect is EUR 1,195 million in 2027.</p><p>End.</p></body></html>"
QUOTE = "The total static effect is EUR 1,195 million in 2027."
SNAPSHOT = f"http://web.archive.org/web/20260501083000/{URL}"


class FakeWeb:
    """The live site (up or down) and the Wayback Machine, behind evidence._download and evidence._save_page_now."""

    def __init__(self, *, site_up: bool = True, archived: bytes | None = PAGE, saves: bool = True, gone: bool = False,
                 capture_status: str = "200") -> None:
        self.site_up, self.archived, self.saves = site_up, archived, saves
        self.calls: list[str] = []
        self.gone, self.capture_status = gone, capture_status

    def get(self, url: str) -> tuple[bytes, str, bool]:
        self.calls.append(url)
        if url == URL:
            if self.gone:
                raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
            if not self.site_up:
                raise urllib.error.URLError("[Errno -2] Name or service not known")
            return PAGE, "text/html", False
        if url.startswith("https://archive.org/wayback/available?"):
            asked = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["url"][0]
            closest = {"available": True, "status": self.capture_status, "url": SNAPSHOT,
                       "timestamp": "20260501083000"} if self.archived and asked == URL else None
            return json.dumps({"url": asked, "archived_snapshots": {"closest": closest} if closest else {}}).encode(), \
                "application/json", False
        if re.fullmatch(rf"https://web\.archive\.org/web/\d{{14}}id_/{re.escape(URL)}", url) and self.archived:
            return self.archived, "text/html", False
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)

    def save(self, url: str) -> str:
        self.calls.append(f"save {url}")
        if not self.saves:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", Message(), None)
        return f"https://web.archive.org/web/20261125101500/{url}"

    def patch(self) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(evidence, "_download", side_effect=self.get))
        stack.enter_context(mock.patch.object(evidence, "_save_page_now", side_effect=self.save))
        return stack


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty debate folder with the archive switched off, whatever the developer's shell sets."""
    monkeypatch.setenv("EVIDENCE_ARCHIVE", "")
    path = tmp_path / "agent"
    (path / "evidence").mkdir(parents=True)
    return path


def _run_command(folder: Path, command: Callable[[mock.Mock], None], web: FakeWeb, **args: object) -> str:
    """Run an evidence.py command against the fake web and return what it printed."""
    output = io.StringIO()
    with web.patch(), contextlib.redirect_stdout(output):
        command(mock.Mock(folder=str(folder), **args))
    return output.getvalue()


def _fetch(folder: Path, web: FakeWeb, *, archive: bool = False) -> str:
    """Run ``fetch`` for URL and return its output."""
    return _run_command(folder, evidence.cmd_fetch, web, url=URL, keywords=[], refresh=False, render=False,
                    archive=archive, max=8)


def _quote(folder: Path, web: FakeWeb, source_file: Path, *, evidence_id: str = "E-PRO-001") -> tuple[str, str]:
    """Run ``quote`` and return the Evidence file's text and the command's output."""
    output = _run_command(folder, evidence.cmd_quote, web, file=str(source_file), range="2-2", id=evidence_id, added_by="PRO",
                   stage="opening", title="Analysis", author="unknown", publisher="Fiscal Council",
                   published="2026", language="en", start_at=None, end_after=None, context=1,
                   translation=None, url=None, force=False)
    return (folder / "evidence" / f"{evidence_id}.md").read_text(encoding="utf-8"), output


def _verify(folder: Path, web: FakeWeb) -> str:
    """Run ``verify --live`` and return its output."""
    return _run_command(folder, evidence.cmd_verify, web, ids=[], live=True)


def _cached_file(folder: Path) -> Path:
    """The cached web page's text file."""
    return next((folder / "evidence" / "files" / "web").glob("*.txt"))


def _archive(folder: Path, web: FakeWeb) -> str:
    """Run ``archive`` without sleeping and return its output."""
    with mock.patch.object(evidence.time, "sleep"):
        return _run_command(folder, evidence.cmd_archive, web)


@pytest.fixture
def cached(folder: Path) -> Path:
    """A folder with the page fetched into the cache."""
    _fetch(folder, FakeWeb())
    return folder


@pytest.fixture
def quoted(cached: Path) -> Path:
    """A folder with the page cached and E-PRO-001 quoted from it."""
    _quote(cached, FakeWeb(), _cached_file(cached))
    return cached


def test_a_site_that_is_down_is_checked_against_its_latest_snapshot(quoted: Path) -> None:
    output = _verify(quoted, FakeWeb(site_up=False))
    assert "| E-PRO-001 | exact | archived 2026-05-01: exact |" in output
    assert SNAPSHOT in output


def test_a_snapshot_without_the_quote_is_missing(quoted: Path) -> None:
    output = _verify(quoted, FakeWeb(site_up=False, archived=PAGE.replace(b"1,195", b"1,250")))
    assert "| E-PRO-001 | exact | archived 2026-05-01: missing |" in output


def test_no_snapshot_leaves_it_unreachable(quoted: Path) -> None:
    assert "| E-PRO-001 | exact | unreachable |" in _verify(quoted, FakeWeb(site_up=False, archived=None))


def test_a_page_the_site_removed_is_not_vouched_for_by_an_old_snapshot(quoted: Path) -> None:
    output = _verify(quoted, FakeWeb(gone=True))
    assert "| E-PRO-001 | exact | unreachable |" in output
    assert "HTTP Error 404" in output


def test_a_capture_of_an_error_page_is_no_snapshot(quoted: Path) -> None:
    assert "| E-PRO-001 | exact | unreachable |" in _verify(quoted, FakeWeb(site_up=False, capture_status="404"))


def test_a_rendered_page_is_not_checked_against_the_unrendered_snapshot(quoted: Path) -> None:
    text_file = _cached_file(quoted)
    rendered = text_file.with_name(text_file.stem + "-rendered.txt")
    text_file.rename(rendered)
    text_file.with_suffix(".json").rename(rendered.with_suffix(".json"))
    evidence_path = quoted / "evidence" / "E-PRO-001.md"
    evidence_path.write_text(evidence_path.read_text(encoding="utf-8").replace(text_file.name, rendered.name), encoding="utf-8")
    web = FakeWeb(site_up=False)
    with mock.patch.object(evidence, "_render_page", side_effect=RuntimeError("render failed: net::ERR_NAME_NOT_RESOLVED")):
        assert "| E-PRO-001 | exact | unreachable |" in _verify(quoted, web)
    assert not [recorded_call for recorded_call in web.calls if "archive.org" in recorded_call]


def test_a_site_that_is_up_is_not_looked_up_in_the_archive(quoted: Path) -> None:
    web = FakeWeb()
    assert "| E-PRO-001 | exact | unchanged |" in _verify(quoted, web)
    assert web.calls == [URL]


def test_the_latest_snapshot_is_cached_with_its_url_and_date(folder: Path) -> None:
    output = _fetch(folder, FakeWeb(site_up=False), archive=True)
    assert "archived 2026-05-01" in output
    metadata = json.loads(_cached_file(folder).with_suffix(".json").read_text(encoding="utf-8"))
    assert (metadata["url"], metadata["archive_url"], metadata["archived"]) == (URL, SNAPSHOT, "2026-05-01")
    assert _cached_file(folder).name.endswith("-archived.txt")


def test_evidence_quoted_from_a_snapshot_names_the_page_and_the_snapshot(folder: Path) -> None:
    _fetch(folder, FakeWeb(site_up=False), archive=True)
    text, _ = _quote(folder, FakeWeb(), _cached_file(folder))
    assert f"url: {URL}\n" in text
    assert f"archive_url: {SNAPSHOT}\n" in text
    assert "accessed: 2026-05-01\n" in text  # the date of the text quoted
    # the site is back, serving the bytes the snapshot kept
    assert "| E-PRO-001 | exact | unchanged |" in _verify(folder, FakeWeb())


def test_a_site_that_is_down_is_checked_against_the_snapshot_the_evidence_names(folder: Path) -> None:
    _fetch(folder, FakeWeb())
    text, _ = _quote(folder, FakeWeb(), _cached_file(folder))
    text = text.replace("---\n\n## Quote", f"archive_url: https://web.archive.org/web/20260301000000/{URL}\n---\n\n## Quote")
    (folder / "evidence" / "E-PRO-001.md").write_text(text, encoding="utf-8")
    web = FakeWeb(site_up=False)
    assert "| E-PRO-001 | exact | archived 2026-03-01: exact |" in _verify(folder, web)
    assert web.calls == [URL, f"https://web.archive.org/web/20260301000000id_/{URL}"]


def test_no_snapshot_fails_the_fetch(folder: Path) -> None:
    with pytest.raises(SystemExit):
        _fetch(folder, FakeWeb(site_up=False, archived=None), archive=True)
    assert list((folder / "evidence").rglob("*.txt")) == []


def test_off_by_default_nothing_is_sent_to_the_archive(cached: Path) -> None:
    web = FakeWeb()
    with mock.patch.dict(os.environ, {"EVIDENCE_ARCHIVE": ""}):
        text, _ = _quote(cached, web, _cached_file(cached))
        assert "archive_url" not in text
        assert web.calls == []
        with pytest.raises(SystemExit):
            _archive(cached, web)
    assert web.calls == []


def test_on_each_quoted_page_is_snapshot_once_and_recorded(cached: Path) -> None:
    web = FakeWeb()
    with mock.patch.dict(os.environ, {"EVIDENCE_ARCHIVE": "1"}):
        first, _ = _quote(cached, web, _cached_file(cached), evidence_id="E-PRO-001")
        second, _ = _quote(cached, web, _cached_file(cached), evidence_id="E-PRO-002")
    snapshot_line = f"archive_url: https://web.archive.org/web/20261125101500/{URL}\n"
    assert snapshot_line in first
    assert snapshot_line in second
    assert web.calls == [f"save {URL}"]


def test_a_failed_snapshot_does_not_fail_the_quote_and_waits_for_archive(cached: Path) -> None:
    with mock.patch.dict(os.environ, {"EVIDENCE_ARCHIVE": "1"}):
        text, quote_out = _quote(cached, FakeWeb(saves=False), _cached_file(cached))
        assert "archive_url" not in text
        assert "evidence.py archive" in quote_out
        output = _archive(cached, FakeWeb())
    assert "E-PRO-001" in output
    text = (cached / "evidence" / "E-PRO-001.md").read_text(encoding="utf-8")
    assert f"archive_url: https://web.archive.org/web/20261125101500/{URL}\n---\n" in text
    assert "> The total static effect" in text


class _Reply(io.BytesIO):
    """A urlopen reply whose body is compressed with the given Content-Encoding."""

    def __init__(self, body: bytes, content_encoding: str | None) -> None:
        compressors: dict[str | None, Callable[[bytes], bytes]] = {"gzip": gzip.compress, "deflate": zlib.compress, None: lambda data: data}
        super().__init__(compressors[content_encoding](body))
        self.headers = {"Content-Type": "text/html; charset=utf-8", **({"Content-Encoding": content_encoding} if content_encoding else {})}

    def __enter__(self) -> Self:
        return self


def _compressed_urlopen(encoding: str | None) -> "mock._patch[mock.MagicMock]":
    """Patch urlopen so the Wayback Machine's id_ reply comes back compressed with *encoding*."""
    bodies = {
        "https://archive.org/wayback/available?": (json.dumps({"archived_snapshots": {"closest": {
            "available": True, "status": "200", "url": SNAPSHOT, "timestamp": "20260501083000"}}}).encode(), None),
        "https://web.archive.org/web/20260501083000id_/": (PAGE, encoding),
    }

    def fake_urlopen(request: urllib.request.Request, **_: object) -> _Reply:
        body, reply_encoding = next(reply for url_prefix, reply in bodies.items() if request.full_url.startswith(url_prefix))
        return _Reply(body, reply_encoding)
    return mock.patch.object(evidence.urllib.request, "urlopen", side_effect=fake_urlopen)


@pytest.mark.parametrize("content_encoding", ["gzip", "deflate"])
def test_a_gzip_or_deflate_snapshot_is_cached_as_readable_text(cached: Path, content_encoding: str) -> None:
    """The Wayback Machine's id_ replies come gzip-encoded even unasked; some sites compress too."""
    with _compressed_urlopen(content_encoding):
        text_file, _ = evidence.fetch_to_cache(cached, URL, refresh=True, archive=True)
        assert QUOTE in text_file.read_text(encoding="utf-8")


def test_the_html_report_links_the_snapshot_beside_the_source(tmp_path: Path) -> None:
    from test_confrontation import Debate as FinishedDebate
    debate = FinishedDebate(tmp_path)
    evidence_path = debate.agent / "evidence" / "E-PRO-001.md"
    evidence_path.write_text(evidence_path.read_text(encoding="utf-8").replace("---\n\n## Quote", f"url: {URL}\narchive_url: {SNAPSHOT}\n---\n\n## Quote"),
                 encoding="utf-8")
    (debate.outputs / "report.md").write_text("# Should the act enter into force?\n\n## 1. Summary\n\n"
                                              "It pays for itself ([E-PRO-001](../agent/evidence/E-PRO-001.md)).\n",
                                              encoding="utf-8")
    page = debate.html()
    assert f'"archive_url": "{SNAPSHOT}"' in page
    assert "e.archive_url" in page and '"archived": "archived copy"' in page
