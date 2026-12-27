"""Watch competitor pages and keep a log of what changed.

Standard library only. Run `python tracker.py` to check every page in
competitors.json, update data/ and rebuild site/index.html.
"""

import argparse
import concurrent.futures
import datetime as dt
import difflib
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from pathlib import Path

AGENT = "competitor-tracker/1.0"
TIMEOUT = 25
MAX_BYTES = 5_000_000
MAX_LOG = 500

# "$1.2M in sales" is a boast, not a price, so amounts in thousands or millions are left out.
PRICE = re.compile(
    r"[$€£₹]\s?\d[\d,]*(?:\.\d{1,2})?(?![\d.,]*\s?(?:[KMB]\b|[mb]illion))"
    r"|\b\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|EUR|GBP|INR)\b"
)
SKIP = {"script", "style", "svg", "noscript", "template", "iframe"}
INLINE = {
    "a", "abbr", "b", "bdi", "cite", "code", "del", "em", "font", "i", "ins", "mark",
    "s", "small", "span", "strike", "strong", "sub", "sup", "time", "u", "wbr",
}
HEADINGS = {"h1", "h2", "h3"}


class PageReader(HTMLParser):
    """Turns a page into (kind, text) lines, one per block of visible text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self._buffer = []
        self._kind = "text"
        self._skipping = 0

    def _flush(self):
        text = " ".join("".join(self._buffer).split())
        self._buffer = []
        if text:
            self.lines.append((self._kind, text))

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self._skipping += 1
        elif not self._skipping and tag not in INLINE:
            # A block inside a heading still belongs to that heading.
            if self._kind in HEADINGS and tag not in HEADINGS:
                self._buffer.append(" ")
                return
            self._flush()
            self._kind = tag if tag in HEADINGS or tag == "title" else "text"

    def handle_endtag(self, tag):
        if tag in SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif not self._skipping and tag not in INLINE:
            if self._kind in HEADINGS and tag != self._kind:
                self._buffer.append(" ")
                return
            self._flush()
            self._kind = "text"

    def handle_data(self, data):
        if not self._skipping:
            self._buffer.append(data)

    def close(self):
        super().close()
        self._flush()


def read_page(markup):
    """Pull out the parts worth tracking: title, headlines, and prices.

    Every other line is kept only as a short fingerprint. That is enough to say
    how much wording moved without storing a copy of somebody else's page.
    """
    reader = PageReader()
    reader.feed(markup)
    reader.close()

    signals, seen, fingerprints, section = [], set(), set(), ""
    for kind, text in reader.lines:
        if kind in HEADINGS:
            section = clip(text, 60)
        if kind == "title":
            signal = {"kind": "title", "where": "", "text": clip(text, 160)}
        elif PRICE.search(text):
            where = "" if kind in HEADINGS else section
            signal = {"kind": "price", "where": where, "text": around_price(text)}
        elif kind in HEADINGS:
            signal = {"kind": "headline", "where": kind, "text": clip(text, 160)}
        else:
            fingerprints.add(hashlib.sha256(text.encode()).hexdigest()[:10])
            continue
        if key(signal) not in seen:
            seen.add(key(signal))
            signals.append(signal)
    return {"signals": signals, "wording": sorted(fingerprints)}


def clip(text, size):
    return text if len(text) <= size else text[: size - 1].rstrip() + "…"


def around_price(text, size=120):
    if len(text) <= size:
        return text
    start = max(0, PRICE.search(text).start() - size // 3)
    piece = text[start : start + size].strip()
    return ("…" if start else "") + piece + ("…" if start + size < len(text) else "")


def key(signal):
    return signal["kind"], signal["where"], signal["text"]


def compare(old, new):
    """List what changed between two readings of the same page."""
    old_keys = {key(s) for s in old["signals"]}
    new_keys = {key(s) for s in new["signals"]}
    removed = [s for s in old["signals"] if key(s) not in new_keys]
    added = [s for s in new["signals"] if key(s) not in old_keys]

    changes = []
    for before in removed:
        after = best_match(before, added)
        if after:
            added.remove(after)
        changes.append({
            "kind": before["kind"],
            "where": before["where"] if before["kind"] == "price" else "",
            "before": before["text"],
            "after": after["text"] if after else None,
        })
    for after in added:
        changes.append({
            "kind": after["kind"],
            "where": after["where"] if after["kind"] == "price" else "",
            "before": None,
            "after": after["text"],
        })

    gone = len(set(old["wording"]) - set(new["wording"]))
    fresh = len(set(new["wording"]) - set(old["wording"]))
    order = {"price": 0, "title": 1, "headline": 2}
    changes.sort(key=lambda c: order[c["kind"]])
    return changes, {"added": fresh, "removed": gone}


def best_match(before, candidates):
    """Find the new line that replaced an old one, if there is an obvious one."""
    best, best_score = None, 0.0
    for after in candidates:
        if after["kind"] != before["kind"]:
            continue
        score = difflib.SequenceMatcher(None, before["text"], after["text"]).ratio()
        if before["kind"] == "title":
            score = 1.0
        elif before["kind"] == "price":
            if after["where"] != before["where"]:
                continue
            # Same plan, same sentence, new number is the change we care about most.
            if PRICE.sub("#", before["text"]) == PRICE.sub("#", after["text"]):
                score = 1.0
        if score > best_score:
            best, best_score = after, score
    return best if best_score >= 0.6 else None


def looks_incomplete(old, new):
    """A block page or half-loaded page must not be logged as a mass deletion."""
    before, after = len(old["signals"]), len(new["signals"])
    return before >= 5 and after < before * 0.4


def fetch(url):
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("only http and https addresses are supported")
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        body = response.read(MAX_BYTES)
        return body.decode(response.headers.get_content_charset() or "utf-8", "replace")


def allowed(url):
    parts = urllib.parse.urlsplit(url)
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(fetch(f"{parts.scheme}://{parts.netloc}/robots.txt").splitlines())
    except urllib.error.HTTPError as error:
        return error.code not in (401, 403)
    return robots.can_fetch(AGENT, url)


def check(page):
    """Read one page. Returns (reading, problem) and never raises."""
    try:
        if not allowed(page["url"]):
            return None, "The site's robots.txt asks trackers not to read this page"
        reading = read_page(fetch(page["url"]))
        if not reading["signals"]:
            return None, "The page loaded but had no title, headlines or prices"
        return reading, None
    except urllib.error.HTTPError as error:
        return None, f"The site answered with error {error.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return None, f"Could not load the page ({getattr(error, 'reason', error)})"


def slug(page):
    words = f"{page['company']} {page['page']}".lower()
    return re.sub(r"[^a-z0-9]+", "-", words).strip("-")


def load(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def run(root, now, reader=check):
    pages = load(root / "competitors.json", {"pages": []})["pages"]
    log = load(root / "data" / "changes.json", [])
    status = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        readings = list(pool.map(reader, pages))

    for page, (reading, problem) in zip(pages, readings):
        path = root / "data" / "pages" / f"{slug(page)}.json"
        previous = load(path, None)
        if reading and previous and looks_incomplete(previous, reading):
            reading, problem = None, "The page came back mostly empty, so this reading was ignored"
        if reading:
            if previous:
                changes, wording = compare(previous, reading)
                if changes:
                    log.insert(0, {
                        "date": now.date().isoformat(),
                        "company": page["company"],
                        "page": page["page"],
                        "url": page["url"],
                        "changes": changes,
                        "wording": wording,
                    })
            save(path, {**reading, "read": now.isoformat(timespec="minutes")})
        status.append({"page": page, "reading": reading or previous, "problem": problem})

    save(root / "data" / "changes.json", log[:MAX_LOG])
    site = root / "site" / "index.html"
    site.parent.mkdir(parents=True, exist_ok=True)
    site.write_text(render(status, log[:MAX_LOG], now, root), encoding="utf-8")
    return status, log


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def long_date(value):
    return f"{value.day} {value:%b %Y}"


def render(status, log, now, root):
    e = html.escape
    month_ago = (now.date() - dt.timedelta(days=30)).isoformat()
    recent = sum(len(entry["changes"]) for entry in log if entry["date"] >= month_ago)

    if log:
        ledger = "".join(render_entry(entry) for entry in log[:60])
    else:
        ledger = (
            '<p class="empty">No changes yet. The first reading is saved, and anything that '
            "moves from here on is listed in this space.</p>"
        )

    rows = "".join(render_row(item) for item in status) or (
        '<tr><td colspan="3">No pages yet. Add one to competitors.json.</td></tr>'
    )
    template = (Path(__file__).parent / "template.html").read_text(encoding="utf-8")
    values = {
        "summary": e(
            f"Last checked {long_date(now)} at {now:%H:%M} UTC. {plural(len(status), 'page')} "
            f"watched, {plural(recent, 'change')} in the last 30 days."
        ),
        "ledger": ledger,
        "rows": rows,
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def render_entry(entry):
    e = html.escape
    date = dt.date.fromisoformat(entry["date"])
    names = {"price": "Price", "title": "Page title", "headline": "Headline"}
    items = []
    for change in entry["changes"][:12]:
        label = names[change["kind"]] + (f", {change['where']}" if change["where"] else "")
        before = f'<del><span class="sr">Was </span>{e(change["before"])}</del>' if change["before"] else ""
        after = f'<ins><span class="sr">Now </span>{e(change["after"])}</ins>' if change["after"] else ""
        items.append(f'<li data-kind="{change["kind"]}"><span class="label">{e(label)}</span>{before}{after}</li>')
    more = len(entry["changes"]) - 12
    if more > 0:
        items.append(f'<li><span class="label">And {plural(more, "more change")}</span></li>')
    wording = entry["wording"]["added"] + entry["wording"]["removed"]
    note = f'<p class="note">{plural(wording, "other line")} of wording also moved.</p>' if wording else ""
    return (
        f'<article><header><time datetime="{entry["date"]}">{long_date(date)}</time>'
        f'<h3><a href="{e(entry["url"], quote=True)}" rel="noopener">{e(entry["company"])}, '
        f'{e(entry["page"])}</a></h3></header><div><ul>{"".join(items)}</ul>{note}</div></article>'
    )


def render_row(item):
    e = html.escape
    page, reading = item["page"], item["reading"]
    signals = reading["signals"] if reading else []
    headline = next((s["text"] for s in signals if s["where"] == "h1"), None) or next(
        (s["text"] for s in signals if s["kind"] in ("title", "headline")), "Not read yet"
    )
    prices = []
    for signal in signals:
        if signal["kind"] == "price":
            for price in PRICE.findall(signal["text"]):
                if price not in prices:
                    prices.append(price)
    shown = ", ".join(prices[:6]) or "None found"
    if len(prices) > 6:
        shown += f" and {len(prices) - 6} more"
    problem = f'<p class="problem">{e(item["problem"])}</p>' if item["problem"] else ""
    return (
        f'<tr><th scope="row"><a href="{e(page["url"], quote=True)}" rel="noopener">{e(page["company"])}</a>'
        f'<span>{e(page["page"])}</span></th><td data-label="Headline">{e(headline)}{problem}</td>'
        f'<td data-label="Prices on the page" class="prices">{e(shown)}</td></tr>'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).parent, help="folder that holds competitors.json")
    args = parser.parse_args()
    status, _ = run(args.root, dt.datetime.now(dt.timezone.utc))
    for item in status:
        print(f"{'skipped' if item['problem'] else 'read   '}  {item['page']['company']}: {item['problem'] or 'ok'}")
    if status and all(item["problem"] for item in status):
        sys.exit("No page could be read.")


if __name__ == "__main__":
    main()
