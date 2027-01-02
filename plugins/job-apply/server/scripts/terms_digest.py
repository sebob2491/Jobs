"""Print what data/known_terms.yaml needs to know about a terms box on a saved page: uv run python
scripts/terms_digest.py page.html "the box's label". The page is opened in the test browser (JOB_APPLY_CHROMIUM_PATH)
with every request refused, and read by the desk's own formjs.BOX_TERMS_JS; nothing is written."""

import asyncio
import os
import sys
from pathlib import Path

from playwright.async_api import async_playwright

from job_apply import agreements
from job_apply.formjs import BOX_TERMS_JS


async def read(page: Path, label: str) -> dict:
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=os.environ.get("JOB_APPLY_CHROMIUM_PATH") or None)
        try:
            tab = await browser.new_page(java_script_enabled=True)
            url = page.resolve().as_uri()

            async def only_the_page(route):
                await (route.continue_() if route.request.url == url else route.abort())

            await tab.route("**/*", only_the_page)
            await tab.goto(url)
            want = " ".join(label.split()).lower()
            for box in await tab.locator("input[type=checkbox]").all():
                said = await box.evaluate("el => [...(el.labels || [])].map((l) => l.textContent).join(' ') "
                                          "|| el.getAttribute('aria-label') || ''")
                if want in " ".join(said.split()).lower():
                    return await box.evaluate(BOX_TERMS_JS)
            raise SystemExit(f"no tick box whose label says: {label}")
        finally:
            await browser.close()


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    got = asyncio.run(read(Path(sys.argv[1]), sys.argv[2]))
    print("label:", " ".join(got["label"].split()))
    print("text:", agreements.text_of(got["html"]))
    print("links:", *sorted(set(got["links"])), sep="\n  ")
    print("missing:", got["missing"])
    for name, sha in agreements.digests(got["label"], got["html"], got["links"]).items():
        print(f"{name} sha256: {sha}")


if __name__ == "__main__":
    main()
