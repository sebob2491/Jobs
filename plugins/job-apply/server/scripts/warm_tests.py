"""Write pytest's rewritten test files once, before a run's workers start.

    uv run python scripts/warm_tests.py
    uv run python scripts/warm_tests.py --browser   # does Playwright's browser start here? 0 when it does, else 1

pytest rewrites the asserts of each test file it imports and keeps the result in __pycache__. On a fresh machine
(CI's) nothing is kept yet, so each of a run's 12 workers rewrites every test file for itself, all at once: about a
minute of a part's time before its first test (the review of Dec 23: 177 CPU seconds to collect the suite with 12
workers, 53 with the files written first). Here a few processes share the files out, by size, and only collect them;
the workers then read what they wrote. Nothing is run, and nothing rests on it: a file that fails to import is said by
pytest itself after, so this always ends with 0.

--browser starts the browser and draws a page in it, so that its system libraries are asked for (from package mirrors
that at times stall or refuse) only where they are missing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / "tests"
AT_ONCE = 4  # at most this many processes (CI's machines have 4 cores)
GIVE_UP = 180  # seconds: a warm-up that takes longer is worth nothing


def shared_out(sizes: dict[str, int], groups: int) -> list[list[str]]:
    """The files in `groups` lists of about the same size, the largest first; no list is empty."""
    lists: list[list[str]] = [[] for _ in range(max(groups, 1))]
    weights = [0] * len(lists)
    for name in sorted(sizes, key=lambda n: (-sizes[n], n)):
        least = weights.index(min(weights))
        lists[least].append(name)
        weights[least] += sizes[name] + 1
    return [names for names in lists if names]


def browser_starts() -> bool:
    """Does the browser the tests use start here, and draw a page's words?"""
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("JOB_APPLY_CHROMIUM_PATH") or None)
            page = browser.new_page()
            page.set_content("<p>Ready</p>")
            drawn = page.evaluate("document.querySelector('p').getBoundingClientRect().width") > 0
            browser.close()
            return bool(drawn)
    except Exception as e:  # (a missing library, or no browser at all: Playwright's own words say which)
        print(f"The browser didn't start: {str(e).strip()[:600]}")
        return False


def main(argv: list[str] | None = None) -> int:
    if "--browser" in (sys.argv[1:] if argv is None else argv):
        return 0 if browser_starts() else 1
    began = time.monotonic()
    sizes = {str(path): path.stat().st_size for path in TESTS.glob("test_*.py")}
    lists = shared_out(sizes, min(AT_ONCE, os.cpu_count() or 1))
    running = [subprocess.Popen([sys.executable, "-m", "pytest", "--collect-only", "-q", *names], cwd=TESTS.parent,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for names in lists]
    failed = 0
    for process in running:
        try:
            failed += process.wait(timeout=max(GIVE_UP - (time.monotonic() - began), 1)) != 0
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            failed += 1
    print(f"{len(sizes)} test files read by {len(running)} processes in {time.monotonic() - began:.0f} s"
          + (f"; {failed} of them didn't finish (pytest says why)" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
