"""Tests for silence detection: story statuses, matching rules, time bounds.

Complements tests/test_silence.py and tests/test_silence_framing_121816.py
by covering paths they do not: expired ('gone') vs active/fading stories,
source de-duplication and lean bucketing, the exact lookback boundary,
and the default reference date.
"""

import sqlite3
from datetime import datetime, timezone

import db
import silence
from silence import SilenceGap, detect_silence


def _setup_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


def _insert_story(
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


def _insert_headline(conn, url, title, source, story_id, last_seen="2025-01-15"):
    db.upsert_headline(
        conn,
        url=url,
        title=title,
        source=source,
        published_at=last_seen,
        first_seen=last_seen,
        last_seen=last_seen,
    )
    conn.execute("UPDATE headlines SET story_id = ? WHERE url = ?", (story_id, url))
    conn.commit()


class TestSilenceStoryStatuses:
    """Active vs fading vs expired ('gone') stories."""

    def test_gone_story_excluded(self):
        """Expired ('gone') stories are not reported even with skewed coverage."""
        conn = _setup_db()
        sid = _insert_story(conn, "gone-story", "Gone Story", status="gone")
        _insert_headline(conn, "http://a.com/1", "Story", "CNN Top Stories", sid)
        _insert_headline(conn, "http://b.com/1", "Story", "NPR News", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert gaps == []

    def test_fading_story_included(self):
        """Fading stories are still reported like active ones."""
        conn = _setup_db()
        sid = _insert_story(conn, "fading-story", "Fading Story", status="fading")
        _insert_headline(conn, "http://a.com/1", "Story", "CNN Top Stories", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].story_id == sid
        assert gaps[0].status == "fading"
        assert gaps[0].silent_side == "right"

    def test_mixed_statuses_only_active_and_fading_reported(self):
        """A mix of statuses yields gaps for active/fading only."""
        conn = _setup_db()
        active = _insert_story(conn, "st-active", "Active Story", status="active")
        fading = _insert_story(conn, "st-fading", "Fading Story", status="fading")
        gone = _insert_story(conn, "st-gone", "Gone Story", status="gone")
        for sid in (active, fading, gone):
            _insert_headline(
                conn, f"http://a.com/{sid}", "Story", "CNN Top Stories", sid
            )

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert sorted(g.story_id for g in gaps) == sorted([active, fading])
        assert all(g.status in ("active", "fading") for g in gaps)


class TestSilenceSourceMatching:
    """Source de-duplication and lean bucketing."""

    def test_duplicate_source_counts_once(self):
        """Multiple headlines from one source count as a single source."""
        conn = _setup_db()
        sid = _insert_story(conn, "dup-source", "Duplicate Source Story")
        for i in range(3):
            _insert_headline(
                conn, f"http://a.com/{i}", f"Story {i}", "CNN Top Stories", sid
            )

        # Three headlines but only one distinct left source.
        gaps = detect_silence(
            conn,
            min_sources_covering=2,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert gaps == []

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].left_sources == ["CNN Top Stories"]

    def test_min_sources_exact_boundary(self):
        """Exactly min_sources_covering sources on one side still flags a gap."""
        conn = _setup_db()
        sid = _insert_story(conn, "exact-threshold", "Exact Threshold Story")
        _insert_headline(conn, "http://a.com/1", "Story", "CNN Top Stories", sid)
        _insert_headline(conn, "http://b.com/1", "Story", "MSNBC Top Stories", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=2,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].story_id == sid

        gaps = detect_silence(
            conn,
            min_sources_covering=3,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert gaps == []

    def test_center_right_source_counts_as_right(self):
        """Center-right outlets (e.g. WSJ) belong to the right bucket."""
        conn = _setup_db()
        sid = _insert_story(conn, "wsj-only", "WSJ Only Story")
        _insert_headline(conn, "http://a.com/1", "Story", "Wall Street Journal", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].silent_side == "left"
        assert gaps[0].right_sources == ["Wall Street Journal"]
        assert gaps[0].left_sources == []

    def test_unknown_and_international_sources_bucket_as_center(self):
        """Sources with unknown/international leans land in center_sources."""
        conn = _setup_db()
        sid = _insert_story(conn, "mixed-center", "Mixed Center Story")
        _insert_headline(conn, "http://a.com/1", "Story", "CNN Top Stories", sid)
        _insert_headline(conn, "http://b.com/1", "Story", "BBC News", sid)
        _insert_headline(conn, "http://c.com/1", "Story", "Totally Unknown Outlet", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].silent_side == "right"
        assert gaps[0].left_sources == ["CNN Top Stories"]
        assert sorted(gaps[0].center_sources) == ["BBC News", "Totally Unknown Outlet"]
        assert gaps[0].right_sources == []


class TestSilenceTimeBoundaries:
    """Lookback window and reference-date handling."""

    def test_last_seen_exactly_at_lookback_boundary_included(self):
        """A story whose last_seen is exactly lookback_days old is included."""
        conn = _setup_db()
        # reference 2025-01-15, lookback 7 → cutoff 2025-01-08 (inclusive)
        sid = _insert_story(conn, "boundary", "Boundary Story", last_seen="2025-01-08")
        _insert_headline(
            conn,
            "http://a.com/1",
            "Story",
            "CNN Top Stories",
            sid,
            last_seen="2025-01-08",
        )

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=7,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        assert gaps[0].story_id == sid

    def test_last_seen_one_day_before_boundary_excluded(self):
        """A story one day older than the lookback window is excluded."""
        conn = _setup_db()
        sid = _insert_story(conn, "stale", "Stale Story", last_seen="2025-01-07")
        _insert_headline(
            conn,
            "http://a.com/1",
            "Story",
            "CNN Top Stories",
            sid,
            last_seen="2025-01-07",
        )

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=7,
            reference_date="2025-01-15",
        )
        assert gaps == []

    def test_default_reference_date_is_today(self, monkeypatch):
        """Without reference_date the current UTC day is used."""

        class _FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)

        monkeypatch.setattr(silence, "datetime", _FrozenDatetime)

        conn = _setup_db()
        fresh = _insert_story(conn, "fresh", "Fresh Story", last_seen="2025-01-15")
        _insert_headline(conn, "http://a.com/1", "Story", "CNN Top Stories", fresh)
        stale = _insert_story(
            conn, "stale-frozen", "Stale Story", last_seen="2025-01-01"
        )
        _insert_headline(
            conn,
            "http://b.com/1",
            "Story",
            "CNN Top Stories",
            stale,
            last_seen="2025-01-01",
        )

        gaps = detect_silence(conn, min_sources_covering=1, lookback_days=7)
        assert [g.story_id for g in gaps] == [fresh]


class TestSilenceGapFields:
    """SilenceGap dataclass defaults and field mirroring."""

    def test_gap_fields_mirror_story_row(self):
        conn = _setup_db()
        sid = _insert_story(
            conn, "field-story", "Field Story", status="fading", score=42.5
        )
        _insert_headline(conn, "http://a.com/1", "Story", "NPR News", sid)

        gaps = detect_silence(
            conn,
            min_sources_covering=1,
            lookback_days=30,
            reference_date="2025-01-15",
        )
        assert len(gaps) == 1
        gap = gaps[0]
        assert gap.story_id == sid
        assert gap.title == "Field Story"
        assert gap.status == "fading"
        assert gap.importance_score == 42.5

    def test_silence_gap_default_field_values(self):
        gap = SilenceGap(
            story_id=7, title="Defaults", status="active", importance_score=1.0
        )
        assert gap.left_sources == []
        assert gap.right_sources == []
        assert gap.center_sources == []
        assert gap.silent_side == ""
