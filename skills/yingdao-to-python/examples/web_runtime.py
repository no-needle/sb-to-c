"""Playwright sync helpers. Keep response bodies local and bounded."""
from contextlib import contextmanager
from fnmatch import fnmatchcase


@contextmanager
def watch_json(page, url_pattern, *, limit=50):
    if not url_pattern or limit < 1:
        raise ValueError("Require a URL pattern and positive limit")
    pending = []

    def collect(response):
        if response.request.resource_type in {"fetch", "xhr"} and fnmatchcase(response.url, url_pattern):
            if len(pending) >= limit:
                pending.pop(0)
            pending.append(response)

    def read():
        while pending:
            response = pending.pop(0)
            if not response.ok:
                raise RuntimeError(f"HTTP {response.status}")
            if response.status != 204 and response.body().strip():
                yield response.json()

    page.on("response", collect)
    try:
        yield read
    finally:
        page.remove_listener("response", collect)
        pending.clear()


def scroll_bottom(target):
    target.evaluate("""node => {
        let el = node;
        while (el && el.scrollHeight <= el.clientHeight) el = el.parentElement;
        const box = el || document.scrollingElement;
        box.scrollTo({top: box.scrollHeight, behavior: 'instant'});
    }""")
