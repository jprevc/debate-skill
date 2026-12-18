# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright==1.65.2"]
# ///
"""Render a JavaScript page in headless Chromium and print it as JSON on stdout.

Usage: uv run --script render.py <url> [--wait-ms 3000]
Output: {"url": <final url>, "status": <http status>, "html": <rendered html>, "links": [[text, href], ...]}

Called by evidence.py fetch --render. Uses Playwright's own browser if installed, otherwise any
Chromium already in ~/.cache/ms-playwright, otherwise asks for `playwright install chromium-headless-shell`.
"""
import argparse
import contextlib
import json
import sys
from pathlib import Path

# playwright is a uv-script-only dependency (not installed for mypy), so it has no stubs here.
from playwright.sync_api import Browser, Error, Playwright, sync_playwright  # type: ignore[import-not-found]

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def find_fallback_browsers() -> list[str]:
    """Returns the paths of the Chromium executables already in ~/.cache/ms-playwright, newest first; empty if none."""
    root = Path.home() / ".cache" / "ms-playwright"
    found = sorted(root.glob("chromium_headless_shell-*/*/chrome-headless-shell"), reverse=True)
    found += sorted(root.glob("chromium-*/chrome-linux*/chrome"), reverse=True)
    return [str(path) for path in found]


def launch_chromium(playwright: Playwright) -> Browser:
    """Returns a launched headless Chromium, trying Playwright's own browser and then any cached one.

    Exits with an install hint when no Chromium can be launched.

    :param playwright: the running Playwright instance.
    :raises Error: when Playwright's own browser fails to launch for a reason other than a missing executable.
    """
    try:
        return playwright.chromium.launch()
    except Error as error:
        if "Executable doesn't exist" not in str(error):
            raise
    for executable_path in find_fallback_browsers():
        try:
            return playwright.chromium.launch(executable_path=executable_path)
        except Error:
            continue
    sys.exit("No Chromium found. Run: uv run --with playwright==1.65.2 playwright install chromium-headless-shell")


def main() -> None:
    """Renders the page named on the command line and prints it as JSON on stdout (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Load a page in headless Chromium and print its text and links as JSON on stdout.")
    parser.add_argument("url", help="address of the page to render")
    parser.add_argument("--wait-ms", type=int, default=3000, help="extra wait in milliseconds after network idle (default 3000)")
    arguments = parser.parse_args()
    with sync_playwright() as playwright:
        browser = launch_chromium(playwright)
        context = browser.new_context(user_agent=USER_AGENT, ignore_https_errors=True, locale="sl-SI")
        page = context.new_page()
        response = page.goto(arguments.url, wait_until="domcontentloaded", timeout=60_000)
        with contextlib.suppress(Error):
            page.wait_for_load_state("networkidle", timeout=20_000)
        page.wait_for_timeout(arguments.wait_ms)
        # Plain links, plus links opened from onclick="window.open('…')" (e.g. dz-rs.si attachments).
        links = page.eval_on_selector_all("a[href], [onclick]", """els => els.flatMap(e => {
            const text = (e.innerText || "").trim().slice(0, 120);
            const out = [];
            if (e.href && !e.href.endsWith("#")) out.push([text, e.href]);
            const m = (e.getAttribute("onclick") || "").match(/window\\.open\\(\\s*['"]([^'"]+)['"]/);
            if (m) out.push([text, new URL(m[1].replace(/&amp;/g, "&"), document.baseURI).href]);
            return out;
        })""")
        json.dump({"url": page.url, "status": response.status if response else None,
                   "html": page.content(), "links": links}, sys.stdout, ensure_ascii=False)
        browser.close()


if __name__ == "__main__":
    main()
