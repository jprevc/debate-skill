"""evidence.py papers: how an OpenAlex work is labelled for the Advocate and the Auditor.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import contextlib
import email.message
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Self
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"))
import evidence  # noqa: E402


def build_work(*, type_: str = "article", venue_type: str = "journal", retracted: bool = False,
         locations: Sequence[dict[str, object]] = ()) -> dict[str, object]:
    return {"type": type_, "is_retracted": retracted,
            "primary_location": {"source": {"type": venue_type}}, "locations": list(locations)}


def build_location(url: str, version: str, *, open_access: bool = True, venue_type: str = "repository",
        pdf_url: str | None = None) -> dict[str, object]:
    return {"landing_page_url": url, "pdf_url": pdf_url, "version": version, "is_oa": open_access, "source": {"type": venue_type}}


def _run_papers_check(key: str | None) -> subprocess.CompletedProcess[str]:
    """Run ``evidence.py papers --check`` in a subprocess with ``key`` as the only OpenAlex key."""
    environment = {name: value for name, value in os.environ.items() if name != "OPENALEX_API_KEY"} | ({"OPENALEX_API_KEY": key} if key else {})
    return subprocess.run([sys.executable, evidence.__file__, "papers", "--check"],
                          capture_output=True, text=True, env=environment)


def test_journal_article_and_review_keep_their_type() -> None:
    assert evidence._work_kind(build_work()) == "article"
    assert evidence._work_kind(build_work(type_="review")) == "review"


def test_an_article_in_a_repository_is_a_preprint() -> None:
    assert evidence._work_kind(build_work(venue_type="repository")) == "preprint"


def test_retraction_is_shown() -> None:
    assert evidence._work_kind(build_work(retracted=True)) == "article · RETRACTED"


def test_copies_prefer_the_pdf_link_and_drop_duplicates() -> None:
    work_record = build_work(locations=[build_location("https://doi.org/10.1/x", "publishedVersion", open_access=False, venue_type="journal"),
                        build_location("https://ssrn.com/x", "submittedVersion", pdf_url="https://ssrn.com/x.pdf"),
                        build_location("https://doi.org/10.1/x", "publishedVersion")])
    assert evidence._paper_copies(work_record) == [("https://doi.org/10.1/x", "publishedVersion", "journal", "closed"),
                                   ("https://ssrn.com/x.pdf", "submittedVersion", "repository", "open")]


def test_abstract_is_rebuilt_from_the_inverted_index() -> None:
    work_record = {"abstract_inverted_index": {"wages": [1], "Minimum": [0], "rose": [2], "and": [3], "fell": [5], "jobs": [4]}}
    assert evidence._paper_abstract(work_record) == "Minimum wages rose and jobs fell"


def test_a_missing_key_is_a_warning() -> None:
    completed = _run_papers_check(None)
    assert completed.returncode == 0
    assert completed.stdout.startswith("WARNING: OPENALEX_API_KEY is not set")


def build_http_429_error(reason: str, *, reset: str = "7200") -> urllib.error.HTTPError:
    headers = email.message.Message()
    headers["Retry-After"] = "0"
    headers["X-RateLimit-Reset"] = reset
    return urllib.error.HTTPError("https://api.openalex.org/works", 429, "Too Many Requests", headers,
                                  io.BytesIO(json.dumps({"reason": reason}).encode()))


class Reply:
    def __init__(self, body: object, headers: dict[str, str]) -> None:
        self.body, self.headers = json.dumps(body).encode(), headers

    def read(self, _: int) -> bytes:
        return self.body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> Literal[False]:
        return False


SEARCH = {"meta": {"count": 0}, "results": []}


def run_papers(*argv: str, key: str | None = "k", **options: object) -> tuple[str, int]:
    """Run papers with OpenAlex mocked; return (stdout, exit code)."""
    arguments = mock.Mock(**{"words": list(argv), "check": False, "since": None, "reviews": False, "open": False, "max": 1,
                     **options})
    printed, code = io.StringIO(), 0
    environment = {"OPENALEX_API_KEY": key} if key else {}
    with mock.patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(printed):
        try:
            evidence.cmd_papers(arguments)
        except SystemExit as system_exit:
            code = system_exit.code if isinstance(system_exit.code, int) else 1 if system_exit.code else 0
    return printed.getvalue(), code


@pytest.fixture(autouse=True)
def _clear_budget() -> None:
    """Start every test with no remembered OpenAlex budget."""
    evidence._budget.clear()


def test_a_spent_budget_is_a_warning_with_the_reset_time() -> None:
    with mock.patch("urllib.request.urlopen", side_effect=build_http_429_error("daily_budget")):
        printed, code = run_papers("rent", "control")
    assert code == 1
    assert "WARNING: OpenAlex budget used up: this key's daily budget is spent; it resets in about 2 h." in printed


def test_without_a_key_the_spent_budget_points_to_a_key() -> None:
    with mock.patch("urllib.request.urlopen", side_effect=build_http_429_error("daily_budget")):
        printed, _ = run_papers("rent", key=None)
    assert "shared daily budget for this network is spent" in printed
    assert "https://openalex.org/settings/api" in printed


def test_a_per_second_limit_is_retried() -> None:
    ok_reply = Reply(SEARCH, {"X-RateLimit-Remaining": "9000", "X-RateLimit-Limit": "10000"})
    with mock.patch("urllib.request.urlopen", side_effect=[build_http_429_error("requests_per_second"), ok_reply]) as urlopen_mock:
        printed, code = run_papers("rent")
    assert (code, urlopen_mock.call_count) == (0, 2)
    assert "WARNING" not in printed


def test_a_low_budget_is_a_warning() -> None:
    low_budget_reply = Reply(SEARCH, {"X-RateLimit-Remaining": "500", "X-RateLimit-Limit": "10000",
                         "X-RateLimit-Credits-Used": "10", "X-RateLimit-Reset": "3600"})
    with mock.patch("urllib.request.urlopen", return_value=low_budget_reply):
        printed, _ = run_papers("rent")
    assert ("WARNING: OpenAlex budget low: this key's budget has about 50 searches left today; "
            "it resets in about 1 h.") in printed


def test_check_with_a_key_reports_the_budget_left() -> None:
    rate_limit_reply = Reply({"rate_limit": {"daily_remaining_usd": 0.75, "daily_budget_usd": 1, "resets_in_seconds": 36000}}, {})
    arguments = mock.Mock(words=[], check=True)
    printed = io.StringIO()
    with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "k"}, clear=True), \
            mock.patch("urllib.request.urlopen", return_value=rate_limit_reply), contextlib.redirect_stdout(printed):
        evidence.cmd_papers(arguments)
    assert printed.getvalue() == ("OPENALEX_API_KEY is set: 75% of today's budget left, about 750 searches; "
                              "it resets in about 10 h.\n")


def test_reviews_filter_on_the_title_not_the_type() -> None:
    """--reviews ranks by the topic and asks for a review word in the title, whatever the work's type:
    economics meta-analyses are typed 'article', and type:review is mostly medicine."""
    with mock.patch("urllib.request.urlopen", return_value=Reply(SEARCH, {})) as urlopen_mock:
        run_papers("minimum", "wage", "employment", reviews=True)
    search_query = urllib.parse.parse_qs(urllib.parse.urlsplit(urlopen_mock.call_args[0][0].full_url).query)
    assert search_query["search"] == ["minimum wage employment"]
    assert "type:review" not in search_query["filter"][0]
    assert "title.search:(review OR " in search_query["filter"][0]
    assert "meta-analysis" in search_query["filter"][0]
