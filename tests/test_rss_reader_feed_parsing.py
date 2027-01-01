"""Deterministic offline tests for rss_reader.py feed parsing (Issue #120).

Every test drives the real feedparser against fixed, in-memory feed strings
(RSS 2.0, Atom, malformed XML, empty feeds) so the parsing behavior is fully
deterministic. All network access is mocked: ``feedparser`` is replaced by a
fake whose ``parse`` only knows how to return pre-canned fixed strings for the
configured URLs and raises if any other URL is requested.
"""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import feedparser as real_feedparser

from rss_reader import backpopulate_daily

# The real parser is captured before any patching so the offline fake can
# still parse fixed strings without touching the network.
_REAL_PARSE = real_feedparser.parse

RSS_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Fixed RSS Feed</title>
    <link>https://fixed.example/rss</link>
    <item>
      <title>Alpha Story</title>
      <link>https://fixed.example/alpha</link>
      <description>Alpha summary.</description>
      <pubDate>Mon, 15 Jun 2026 12:00:00 GMT</pubDate>
      <guid>https://fixed.example/alpha</guid>
    </item>
    <item>
      <title>Delta Story</title>
      <link>https://fixed.example/delta</link>
      <description>Delta summary.</description>
      <pubDate>Tue, 16 Jun 2026 09:30:00 GMT</pubDate>
      <guid>https://fixed.example/delta</guid>
    </item>
  </channel>
</rss>
"""

ATOM_FEED = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Fixed Atom Feed</title>
  <link href="https://fixed.example/atom"/>
  <entry>
    <title>Beta Story</title>
    <link href="https://fixed.example/beta"/>
    <updated>2026-06-15T13:00:00Z</updated>
    <summary>Beta summary.</summary>
  </entry>
</feed>
"""

RSS_MISSING_FIELDS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Missing Fields Feed</title>
    <item>
      <link>https://fixed.example/no-title</link>
      <description>No title summary.</description>
      <pubDate>Mon, 15 Jun 2026 12:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Undated Item</title>
      <link>https://fixed.example/undated</link>
      <description>No date summary.</description>
    </item>
  </channel>
</rss>
"""

RSS_DUPLICATE_ITEMS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Duplicate Feed</title>
    <item>
      <title>Duplicate Story</title>
      <link>https://fixed.example/duplicate</link>
      <description>Duplicate summary.</description>
      <pubDate>Mon, 15 Jun 2026 12:00:00 GMT</pubDate>
      <guid>https://fixed.example/duplicate</guid>
    </item>
    <item>
      <title>Duplicate Story</title>
      <link>https://fixed.example/duplicate</link>
      <description>Duplicate summary.</description>
      <pubDate>Mon, 15 Jun 2026 12:00:00 GMT</pubDate>
      <guid>https://fixed.example/duplicate</guid>
    </item>
  </channel>
</rss>
"""

# Truncated XML: feedparser flags bozo and yields one empty, unusable entry.
MALFORMED_XML = "<rss><channel><item><title>Broken"

# Not XML at all: feedparser flags bozo with zero entries.
NON_XML_GARBAGE = "this is definitely not a feed <<< >>>"

EMPTY_RSS_FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss version="2.0"><channel><title>Empty RSS</title>'
    "<link>https://fixed.example/empty-rss</link></channel></rss>"
)

EMPTY_ATOM_FEED = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<feed xmlns="http://www.w3.org/2005/Atom"><title>Empty Atom</title>'
    '<link href="https://fixed.example/empty-atom"/></feed>'
)


def make_offline_feedparser(feed_strings: dict[str, str]):
    """Build a feedparser stand-in that only serves the given fixed strings.

    Returns ``(namespace, calls)`` where ``namespace`` replaces the
    ``feedparser`` module reference and ``calls`` collects every requested
    URL. Requesting any URL outside *feed_strings* raises, proving the test
    never reaches the network.
    """
    calls: list[str] = []

    def fake_parse(url, **_kwargs):
        calls.append(url)
        if url not in feed_strings:
            raise AssertionError(
                f"Unexpected network fetch attempted for {url!r}: "
                "all network calls must be mocked in tests"
            )
        return _REAL_PARSE(feed_strings[url])

    return SimpleNamespace(parse=fake_parse), calls


def run_backpopulate(
    test: unittest.TestCase,
    feed_url: str,
    feed_string: str,
    feed_name: str = "Fixed Outlet",
) -> tuple[int, Path, list[str]]:
    """Run backpopulate_daily over one fixed feed string; return (count, dir, calls)."""
    feeds = {feed_url: feed_string}
    offline, calls = make_offline_feedparser(feeds)
    config = {
        "feeds": [{"name": feed_name, "url": feed_url}],
        "settings": {},
    }
    temp_dir = tempfile.TemporaryDirectory()
    test.addCleanup(temp_dir.cleanup)
    output_dir = Path(temp_dir.name)
    with patch("rss_reader.feedparser", offline):
        count = backpopulate_daily(config, output_dir, None, 6, 300)
    return count, output_dir, calls


class TestBackpopulateWithFixedFeedStrings(unittest.TestCase):
    """backpopulate_daily driven by real parsing of fixed feed strings."""

    def test_rss_feed_string_parses_into_daily_digest(self) -> None:
        """A well-formed RSS 2.0 string yields one digest file per publish day."""
        url = "https://fixed.example/rss.xml"
        count, output_dir, calls = run_backpopulate(self, url, RSS_FEED)

        self.assertEqual(count, 2)
        self.assertEqual(calls, [url])

        first_day = (output_dir / "daily-news-2026-06-15.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("## Alpha Story", first_day)
        self.assertIn("- Link: https://fixed.example/alpha", first_day)
        self.assertIn("Alpha summary.", first_day)
        self.assertIn("- Source: Fixed Outlet", first_day)

        second_day = (output_dir / "daily-news-2026-06-16.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("## Delta Story", second_day)
        self.assertIn("- Link: https://fixed.example/delta", second_day)

    def test_atom_feed_string_parses_into_daily_digest(self) -> None:
        """An Atom feed string is parsed with its <updated> date as publish date."""
        url = "https://fixed.example/atom.xml"
        count, output_dir, calls = run_backpopulate(self, url, ATOM_FEED)

        self.assertEqual(count, 1)
        self.assertEqual(calls, [url])

        content = (output_dir / "daily-news-2026-06-15.md").read_text(encoding="utf-8")
        self.assertIn("## Beta Story", content)
        self.assertIn("- Link: https://fixed.example/beta", content)
        self.assertIn("Beta summary.", content)
        self.assertIn("- Source: Fixed Outlet", content)

    def test_missing_titles_and_dates_in_feed_string(self) -> None:
        """Items without a title fall back to Untitled; items without a date are skipped."""
        url = "https://fixed.example/missing.xml"
        count, output_dir, _calls = run_backpopulate(self, url, RSS_MISSING_FIELDS)

        # Only the dated item is staged; the undated item is dropped.
        self.assertEqual(count, 1)
        content = (output_dir / "daily-news-2026-06-15.md").read_text(encoding="utf-8")
        self.assertIn("## Untitled", content)
        self.assertIn("No title summary.", content)
        self.assertNotIn("Undated Item", content)
        self.assertNotIn("https://fixed.example/undated", content)

    def test_malformed_xml_strings_produce_no_digest(self) -> None:
        """Truncated XML and non-XML payloads parse without raising and write nothing."""
        url = "https://fixed.example/broken.xml"
        for label, feed_string in (
            ("malformed", MALFORMED_XML),
            ("non-xml", NON_XML_GARBAGE),
        ):
            with self.subTest(kind=label):
                count, output_dir, calls = run_backpopulate(
                    self, url, feed_string, feed_name="Broken Outlet"
                )
                self.assertEqual(count, 0)
                self.assertEqual(calls, [url])
                self.assertEqual(list(output_dir.iterdir()), [])

    def test_duplicate_entries_in_feed_string_are_kept(self) -> None:
        """Identical items in one feed are both rendered into the digest."""
        url = "https://fixed.example/dupes.xml"
        count, output_dir, _calls = run_backpopulate(self, url, RSS_DUPLICATE_ITEMS)

        self.assertEqual(count, 1)
        content = (output_dir / "daily-news-2026-06-15.md").read_text(encoding="utf-8")
        self.assertEqual(content.count("## Duplicate Story"), 2)
        self.assertEqual(content.count("- Link: https://fixed.example/duplicate"), 2)

    def test_empty_feed_strings_write_no_files(self) -> None:
        """Valid-but-empty RSS and Atom feeds parse cleanly and write nothing."""
        for label, feed_string in (
            ("empty-rss", EMPTY_RSS_FEED),
            ("empty-atom", EMPTY_ATOM_FEED),
        ):
            with self.subTest(kind=label):
                url = "https://fixed.example/empty.xml"
                count, output_dir, calls = run_backpopulate(
                    self, url, feed_string, feed_name="Empty Outlet"
                )
                self.assertEqual(count, 0)
                self.assertEqual(calls, [url])
                self.assertEqual(list(output_dir.iterdir()), [])


class TestMainPipelineWithFixedFeedStrings(unittest.TestCase):
    """The CLI pipeline stores headlines parsed from fixed feed strings.

    Tracking, dashboard, alerts, and digest are mocked out; only feed
    fetching/parsing and database writes run for real.
    """

    def _run_pipeline(
        self, config_path: Path, output_dir: Path, offline
    ) -> io.StringIO:
        """Run the CLI pipeline with feedparser faked in both modules.

        ``fetcher`` and ``rss_reader`` each hold their own ``feedparser``
        reference, so both must be replaced to guarantee no network access
        (the fetch path and the first-run backpopulate both parse feeds).
        """
        import rss_reader

        stdout = io.StringIO()
        argv = [
            "rss_reader.py",
            "--config",
            str(config_path),
            "--output-dir",
            str(output_dir),
        ]
        with (
            patch.object(sys, "argv", argv),
            patch("fetcher.feedparser", offline),
            patch("rss_reader.feedparser", offline),
            patch("rss_reader.tracker.track_stories", return_value=[]),
            patch("rss_reader.dashboard.generate"),
            patch("rss_reader.alerts.run_alerts", return_value=0),
            patch("rss_reader.digest.run_digest", return_value=False),
            redirect_stdout(stdout),
        ):
            rss_reader.main()
        return stdout

    def test_main_pipeline_stores_fixed_feed_items(self) -> None:
        """The pipeline persists RSS and Atom items; duplicate links collapse to one row."""
        import db as db_mod

        rss_url = "https://fixed.example/main-rss.xml"
        atom_url = "https://fixed.example/main-atom.xml"
        offline, calls = make_offline_feedparser(
            {rss_url: RSS_FEED, atom_url: ATOM_FEED}
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            config_path = root / "feeds.yaml"
            config_path.write_text(
                "feeds:\n"
                f"  - name: RSS Outlet\n    url: {rss_url}\n"
                f"  - name: Atom Outlet\n    url: {atom_url}\n"
                "settings:\n"
                "  max_item_age_days: 0\n",
                encoding="utf-8",
            )
            stdout = self._run_pipeline(config_path, output_dir, offline)

            # Every URL was served from the fixed strings only: once by the
            # fetch path and once by the first-run backpopulate.
            self.assertEqual(sorted(set(calls)), sorted([rss_url, atom_url]))
            self.assertEqual(len(calls), 4)
            self.assertIn("headlines processed", stdout.getvalue())

            conn = db_mod.connect(output_dir / "memory_whole.db")
            try:
                rows = conn.execute(
                    "SELECT url, title, source, published_at FROM headlines "
                    "ORDER BY url"
                ).fetchall()
            finally:
                conn.close()

            titles = {row["title"]: row for row in rows}
            self.assertEqual(set(titles), {"Alpha Story", "Delta Story", "Beta Story"})
            self.assertEqual(titles["Alpha Story"]["source"], "RSS Outlet")
            self.assertEqual(titles["Alpha Story"]["published_at"], "2026-06-15")
            self.assertEqual(titles["Delta Story"]["published_at"], "2026-06-16")
            # Atom <updated> drives the publish date for the Atom entry.
            self.assertEqual(titles["Beta Story"]["source"], "Atom Outlet")
            self.assertEqual(titles["Beta Story"]["published_at"], "2026-06-15")

    def test_main_pipeline_stores_duplicate_link_once(self) -> None:
        """Two identical feed items with the same link upsert to a single headline row."""
        import db as db_mod

        dup_url = "https://fixed.example/main-dupes.xml"
        offline, calls = make_offline_feedparser({dup_url: RSS_DUPLICATE_ITEMS})

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            output_dir = root / "output"
            config_path = root / "feeds.yaml"
            config_path.write_text(
                "feeds:\n"
                f"  - name: Dup Outlet\n    url: {dup_url}\n"
                "settings:\n"
                "  max_item_age_days: 0\n",
                encoding="utf-8",
            )
            self._run_pipeline(config_path, output_dir, offline)

            # Fetch path plus first-run backpopulate; both served offline.
            self.assertEqual(calls, [dup_url, dup_url])

            conn = db_mod.connect(output_dir / "memory_whole.db")
            try:
                rows = conn.execute("SELECT url, title FROM headlines").fetchall()
            finally:
                conn.close()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["url"], "https://fixed.example/duplicate")
            self.assertEqual(rows[0]["title"], "Duplicate Story")


if __name__ == "__main__":
    unittest.main()
