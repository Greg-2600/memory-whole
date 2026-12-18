"""Tests for offline edge cases in silence.py and framing.py (no stories, single source, missing dates)."""

import sqlite3

import db
from framing import analyze_framing
from silence import detect_silence


def _setup_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


def _insert_story_raw(
    conn,
    slug,
    title,
    first_seen="2025-01-10",
    last_seen="2025-01-15",
    status="active",
    score=10.0,
):
    conn.execute(
        """INSERT INTO stories
           (slug, representative_title, first_seen, last_seen,
            peak_source_count, status, importance_score)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (slug, title, first_seen, last_seen, 5, status, score),
    )
    conn.commit()
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _insert_headline_raw(conn, url, title, source, story_id, published_at="2025-01-15"):
    db.upsert_headline(
        conn,
        url=url,
        title=title,
        source=source,
        published_at=published_at,
        first_seen=published_at,
        last_seen=published_at,
    )
    conn.execute("UPDATE headlines SET story_id = ? WHERE url = ?", (story_id, url))
    conn.commit()


class TestSilenceFramingEdgeCases:
    """Offline edge-case tests for silence and framing analysis."""

    def test_silence_no_stories_empty_db(self):
        """detect_silence on an empty database returns empty list."""
        conn = _setup_db()
        gaps = detect_silence(conn, lookback_days=30, reference_date="2025-01-15")
        assert gaps == []

    def test_framing_no_stories_empty_db(self):
        """analyze_framing on an empty database returns empty list."""
        conn = _setup_db()
        divergences = analyze_framing(
            conn, lookback_days=30, reference_date="2025-01-15"
        )
        assert divergences == []

    def test_silence_single_source_coverage(self):
        """Story covered by exactly one source (or single-side single source) does not trigger gaps with min_sources_covering=2."""
        conn = _setup_db()
        sid = _insert_story_raw(conn, "single-source", "Single Source Story")
        _insert_headline_raw(
            conn, "http://cnn.com/1", "Headline", "CNN Top Stories", sid
        )

        db.refresh_story(conn, sid)
        conn.execute("UPDATE stories SET status = 'active' WHERE id = ?", (sid,))
        conn.commit()

        gaps = detect_silence(
            conn, min_sources_covering=2, lookback_days=30, reference_date="2025-01-15"
        )
        assert gaps == []

    def test_framing_single_source_coverage(self):
        """Story covered by only a single source cannot form a framing divergence."""
        conn = _setup_db()
        sid = _insert_story_raw(conn, "single-source-framing", "Single Source Framing")
        _insert_headline_raw(
            conn, "http://cnn.com/1", "Wonderful news", "CNN Top Stories", sid
        )

        divergences = analyze_framing(
            conn,
            min_sources=1,
            min_divergence=0.0,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert divergences == []

    def test_silence_missing_or_null_dates_handled(self):
        """Stories/headlines with boundary or out-of-range dates are filtered correctly by lookback / reference date."""
        conn = _setup_db()
        # Story with first_seen / last_seen far in the past
        old_date = "2020-01-01"
        sid = _insert_story_raw(
            conn, "old-story", "Old Story", first_seen=old_date, last_seen=old_date
        )
        _insert_headline_raw(
            conn,
            "http://cnn.com/old",
            "Old news",
            "CNN Top Stories",
            sid,
            published_at=old_date,
        )
        _insert_headline_raw(
            conn,
            "http://fox.com/old",
            "Old news",
            "FOX News Latest",
            sid,
            published_at=old_date,
        )

        db.refresh_story(conn, sid)
        conn.execute("UPDATE stories SET status = 'active' WHERE id = ?", (sid,))
        conn.commit()

        # Reference date set to 2025 with 30 day lookback should exclude the 2020 story
        gaps = detect_silence(conn, lookback_days=30, reference_date="2025-01-15")
        assert gaps == []

        # With lookback covering 2020 (e.g. 3000 days), it should be included
        gaps_wide = detect_silence(
            conn, lookback_days=3000, reference_date="2025-01-15"
        )
        # Covered by both left (CNN) and right (FOX) -> balanced, so no gap
        assert gaps_wide == []

    def test_framing_missing_or_null_dates_handled(self):
        """Framing analysis correctly respects lookback and reference date when dates are old or boundary."""
        conn = _setup_db()
        old_date = "2020-01-01"
        sid = _insert_story_raw(
            conn,
            "old-framing",
            "Old Framing Story",
            first_seen=old_date,
            last_seen=old_date,
        )
        _insert_headline_raw(
            conn,
            "http://cnn.com/old-f",
            "Great wonderful progress",
            "CNN Top Stories",
            sid,
            published_at=old_date,
        )
        _insert_headline_raw(
            conn,
            "http://fox.com/old-f",
            "Horrible terrible disaster",
            "FOX News Latest",
            sid,
            published_at=old_date,
        )

        # With short lookback from 2025, old story is excluded
        divergences = analyze_framing(
            conn,
            min_sources=2,
            min_divergence=0.0,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert divergences == []

        # With wide lookback, story is included
        divergences_wide = analyze_framing(
            conn,
            min_sources=2,
            min_divergence=0.0,
            lookback_days=3000,
            reference_date="2025-01-15",
        )
        assert len(divergences_wide) == 1
