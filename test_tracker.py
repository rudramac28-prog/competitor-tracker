import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import tracker

PAGE = """<html><head><title>Acme pricing</title><style>.x{{}}</style></head><body>
<h1>Send <span>more</span> email</h1><script>var price = "$999"</script>
<div><h3>Growth</h3><p><span>$</span><span>{growth}</span> per month</p></div>
<div><h3>Scale</h3><p>$97 per month</p></div>
<h2>Questions</h2><h2>Integrations</h2><p>{wording}</p></body></html>"""


def reading(growth="37", wording="Cancel any time."):
    return tracker.read_page(PAGE.format(growth=growth, wording=wording))


class ReadPage(unittest.TestCase):
    def test_finds_title_headlines_and_prices(self):
        found = {tracker.key(s) for s in reading()["signals"]}
        self.assertIn(("title", "", "Acme pricing"), found)
        self.assertIn(("headline", "h1", "Send more email"), found)
        self.assertIn(("price", "Growth", "$37 per month"), found)

    def test_ignores_scripts(self):
        self.assertNotIn("$999", json.dumps(reading()))

    def test_big_round_boasts_are_not_prices(self):
        for text in ("$1.2M in sales", "closed $900K", "$3 million raised"):
            self.assertIsNone(tracker.PRICE.search(text), text)
        for text in ("$1,200 a year", "$0.02 per credit", "€49/mo", "29 USD"):
            self.assertIsNotNone(tracker.PRICE.search(text), text)

    def test_does_not_store_ordinary_wording(self):
        self.assertNotIn("Cancel any time", json.dumps(reading()))


class Compare(unittest.TestCase):
    def test_same_page_has_no_changes(self):
        changes, wording = tracker.compare(reading(), reading())
        self.assertEqual(changes, [])
        self.assertEqual(wording, {"added": 0, "removed": 0})

    def test_price_change_is_paired_with_its_plan(self):
        changes, _ = tracker.compare(reading("37"), reading("47"))
        self.assertEqual(changes, [{
            "kind": "price", "where": "Growth",
            "before": "$37 per month", "after": "$47 per month",
        }])

    def test_wording_is_counted_not_listed(self):
        changes, wording = tracker.compare(reading(), reading(wording="Yearly only."))
        self.assertEqual(changes, [])
        self.assertEqual(wording, {"added": 1, "removed": 1})


class Run(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        page = {"company": "Acme <b>", "page": "pricing", "url": "https://example.com/pricing"}
        (self.root / "competitors.json").write_text(json.dumps({"pages": [page]}), encoding="utf-8")

    def go(self, day, result):
        now = dt.datetime(2026, 1, day, 6, 0, tzinfo=dt.timezone.utc)
        return tracker.run(self.root, now, reader=lambda page: result)

    def site(self):
        return (self.root / "site" / "index.html").read_text(encoding="utf-8")

    def test_first_run_logs_nothing_then_change_is_logged(self):
        _, log = self.go(1, (reading("37"), None))
        self.assertEqual(log, [])
        self.assertIn("No changes yet", self.site())
        _, log = self.go(2, (reading("47"), None))
        self.assertEqual(len(log), 1)
        self.assertIn("$47 per month", self.site())

    def test_names_are_escaped(self):
        self.go(1, (reading(), None))
        self.assertIn("Acme &lt;b&gt;", self.site())
        self.assertNotIn("Acme <b>", self.site())

    def test_block_page_does_not_wipe_the_saved_reading(self):
        self.go(1, (reading(), None))
        blocked = tracker.read_page("<title>Just a moment</title>")
        status, log = self.go(2, (blocked, None))
        self.assertEqual(log, [])
        self.assertIn("mostly empty", status[0]["problem"])
        _, log = self.go(3, (reading(), None))
        self.assertEqual(log, [])

    def test_failed_page_is_reported(self):
        status, _ = self.go(1, (None, "The site answered with error 500"))
        self.assertIn("error 500", self.site())


if __name__ == "__main__":
    unittest.main()
