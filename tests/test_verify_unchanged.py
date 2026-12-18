"""verify --live: a live download byte-identical to the cached one is `unchanged`, not text-matched again.

Run: uv run --with markdown==3.7 --with pytest==9.2.0 pytest tests
"""
import contextlib
import io
import sys
from pathlib import Path
from unittest import mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "debate" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import evidence  # noqa: E402

URL = "https://example.org/analysis.html"
PAGE = b"<html><body><p>The total static effect is EUR 1,195 million in 2027.</p></body></html>"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A debate folder with URL cached and E-PRO-001 quoting it."""
    path = tmp_path / "agent"
    (path / "evidence").mkdir(parents=True)
    with mock.patch.object(evidence, "_download", return_value=(PAGE, "text/html", False)):
        text_file, _ = evidence.fetch_to_cache(path, URL)
    source_file = text_file.relative_to(path)
    (path / "evidence" / "E-PRO-001.md").write_text(
        f"---\nid: E-PRO-001\nurl: {URL}\nsource_file: {source_file}\n---\n\n## Quote\n\n"
        "> The total static effect is EUR 1,195 million in 2027.\n\n## Audit\n", encoding="utf-8")
    return path


def _verify(folder: Path, live_bytes: bytes) -> str:
    """Run ``verify --live`` with *live_bytes* as the live download and return its output."""
    output = io.StringIO()
    with mock.patch.object(evidence, "_download", return_value=(live_bytes, "text/html", False)), \
            contextlib.redirect_stdout(output):
        evidence.cmd_verify(mock.Mock(folder=str(folder), ids=[], live=True))
    return output.getvalue()


def test_same_bytes_are_unchanged(folder: Path) -> None:
    assert "| E-PRO-001 | exact | unchanged |" in _verify(folder, PAGE)


def test_changed_bytes_are_text_matched(folder: Path) -> None:
    assert "| E-PRO-001 | exact | exact |" in _verify(folder, PAGE.replace(b"<body>", b"<body><p>New.</p>"))
    assert "| E-PRO-001 | exact | missing |" in _verify(folder, PAGE.replace(b"1,195", b"1,250"))
