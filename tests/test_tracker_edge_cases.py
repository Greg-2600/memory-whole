"""Edge case unit tests for the tracker module."""

from __future__ import annotations

import sqlite3
import unittest

import db
import tracker


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


def _insert_headlines(conn: sqlite3.Connection, items: list[dict]) -> None:
    for item in items:
        db.upsert_headline(conn, **item)
    conn.commit()


class TestTrackerEdgeCases(unittest.TestCase):
    """Edge case tests for tracker.py covering first run, repeated items, disappearance/return, empty inputs, unicode, and corrupted state."""

    def test_first_run_with_no_prior_state(self) -> None:
        """First run on empty database initializes tables, tracks new headlines correctly."""
        conn = _make_conn()
        self.assertEqual(db.story_count(conn), 0)
        self.assertEqual(db.headline_count(conn), 0)

        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/item1",
                    "title": "First Ever Headline About Space Exploration",
                    "source": "Source A",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "Brand new headline about space.",
                },
                {
                    "url": "http://example.com/item2",
                    "title": "Completely Unrelated Financial Markets Update",
                    "source": "Source B",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "Stocks surge on tech earnings.",
                },
            ],
        )

        events = tracker.track_stories(conn)
        self.assertIsInstance(events, list)
        self.assertEqual(db.story_count(conn), 2)
        self.assertEqual(db.headline_count(conn), 2)
        conn.close()

    def test_repeated_items(self) -> None:
        """Running tracker multiple times with same items does not duplicate stories or create bogus events."""
        conn = _make_conn()
        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/repeat",
                    "title": "Repeated Story Headline for Testing",
                    "source": "Source A",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "Testing repetition.",
                },
            ],
        )

        tracker.track_stories(conn)
        count1 = db.story_count(conn)

        # Upsert headline again (simulating refetch) and re-track
        db.upsert_headline(
            conn,
            url="http://example.com/repeat",
            title="Repeated Story Headline for Testing",
            source="Source A",
            published_at="2026-06-01",
            first_seen="2026-06-01",
            last_seen="2026-06-02",
            summary="Testing repetition.",
        )
        conn.commit()

        events2 = tracker.track_stories(conn)
        count2 = db.story_count(conn)

        self.assertEqual(count1, count2)
        self.assertEqual(count1, 1)
        self.assertEqual(events2, [])
        conn.close()

    def test_items_that_disappear_and_return(self) -> None:
        """Stories that disappear (absent from recent window) and later return are handled cleanly."""
        conn = _make_conn()
        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/comeback",
                    "title": "Disappearing Story Headline",
                    "source": "Source A",
                    "published_at": "2026-05-01",
                    "first_seen": "2026-05-01",
                    "last_seen": "2026-05-01",
                    "summary": "Will disappear and return.",
                },
            ],
        )
        tracker.track_stories(conn)

        # Track with cluster_days=1 where published_at is older
        events_gone = tracker.track_stories(conn, cluster_days=1)
        self.assertIsInstance(events_gone, list)

        # Return with a new headline on the same topic / title
        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/comeback-2",
                    "title": "Disappearing Story Headline Returns",
                    "source": "Source B",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "It is back.",
                },
            ],
        )
        events_return = tracker.track_stories(conn, cluster_days=14)
        self.assertIsInstance(events_return, list)
        self.assertGreaterEqual(db.story_count(conn), 1)
        conn.close()

    def test_empty_inputs(self) -> None:
        """Empty database or zero headlines produces no stories, no errors, and empty event list."""
        conn = _make_conn()
        events = tracker.track_stories(conn)
        self.assertEqual(events, [])
        self.assertEqual(db.story_count(conn), 0)
        self.assertEqual(db.headline_count(conn), 0)
        conn.close()

    def test_unicode_keys(self) -> None:
        """Titles, sources, URLs, and summaries with heavy unicode, emojis, and non-ASCII characters track successfully."""
        conn = _make_conn()
        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/unicode-émojis-🚀",
                    "title": "🚀 Major Breakthrough in 🔬 Science & Résumé AI 🌟",
                    "source": "Le Monde & 联合早报",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "Café, naïve façade, résumé — all working smoothly.",
                },
                {
                    "url": "http://example.com/unicode-2",
                    "title": "🚀 Breakthrough in Science & Résumé AI (Update)",
                    "source": "Deutsche Welle",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "More unicode details: Über, Grüße, ñ, ö, ü.",
                },
            ],
        )

        events = tracker.track_stories(conn)
        self.assertIsInstance(events, list)
        self.assertGreater(db.story_count(conn), 0)

        story_row = conn.execute(
            "SELECT representative_title, slug FROM stories"
        ).fetchone()
        self.assertIsNotNone(story_row)
        self.assertIsInstance(story_row["representative_title"], str)
        self.assertIsInstance(story_row["slug"], str)
        conn.close()

    def test_corrupted_or_partial_stored_state(self) -> None:
        """Handling of missing table rows, orphan stories, or partial/missing fields during tracking/refresh."""
        conn = _make_conn()
        _insert_headlines(
            conn,
            [
                {
                    "url": "http://example.com/orphan",
                    "title": "Orphan Headline Test",
                    "source": "Source X",
                    "published_at": "2026-06-01",
                    "first_seen": "2026-06-01",
                    "last_seen": "2026-06-01",
                    "summary": "No story initially.",
                },
            ],
        )

        # Force a partial/corrupted story record (e.g. missing columns/constraints or malformed row state)
        conn.execute(
            "INSERT INTO stories (slug, representative_title, first_seen, last_seen, importance_score, status) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "ghost-story",
                "Ghost Representative Title",
                "2026-05-01",
                "2026-05-01",
                1.0,
                "active",
            ),
        )
        conn.commit()

        # tracker / refresh should not crash when encountering orphan headlines or anomalous stories
        events = tracker.track_stories(conn)
        self.assertIsInstance(events, list)
        self.assertGreater(db.story_count(conn), 0)
        conn.close()


if __name__ == "__main__":
    unittest.main()
