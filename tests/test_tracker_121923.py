"""Tests for tracker.py: clustering fallbacks, merge events, and time bounds.

Complements tests/test_tracker.py by covering paths it does not: the
``_cluster_headlines`` wrapper (hybrid index mapping, the scikit-learn
fallback, and the missing-dependency guard), duplicate slug handling,
merge-event edge cases with missing story rows, the inclusive lookback
boundary anchored to the newest headline, ``use_embeddings`` /
``cluster_days`` pass-through, and file-backed or uninitialised databases.
"""

import sqlite3

import pytest

import db
import tracker
from utils import slugify


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


def _add_headline(
    conn: sqlite3.Connection,
    url: str,
    title: str,
    source: str,
    *,
    first_seen: str = "2026-03-27",
    last_seen: str = "2026-03-27",
    summary: str = "",
) -> None:
    db.upsert_headline(
        conn,
        url=url,
        title=title,
        source=source,
        published_at=last_seen,
        first_seen=first_seen,
        last_seen=last_seen,
        summary=summary,
    )
    conn.commit()


def _assign_headline(conn: sqlite3.Connection, url: str, story_id: int) -> None:
    conn.execute("UPDATE headlines SET story_id = ? WHERE url = ?", (story_id, url))
    conn.commit()


def _headline_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, url, title, source, published_at, first_seen, last_seen,"
        " summary, story_id FROM headlines ORDER BY id"
    ).fetchall()


class TestClusterHeadlinesEdgeCases:
    """Direct coverage of the _cluster_headlines wrapper."""

    def test_empty_input_returns_empty_list(self) -> None:
        assert tracker._cluster_headlines([]) == []

    def test_hybrid_path_maps_index_groups_and_forwards_kwargs(
        self, monkeypatch
    ) -> None:
        conn = _make_conn()
        for i in range(3):
            _add_headline(conn, f"http://example.com/h{i}", f"Headline {i}", "CNN")
        rows = _headline_rows(conn)

        recorded: dict = {}

        def fake_hybrid(
            headlines, min_cluster_size=2, use_embeddings=None
        ) -> list[list[int]]:
            recorded["min_cluster_size"] = min_cluster_size
            recorded["use_embeddings"] = use_embeddings
            recorded["count"] = len(headlines)
            return [[2, 0]]

        monkeypatch.setattr(tracker, "_hybrid_cluster_headlines", fake_hybrid)
        groups = tracker._cluster_headlines(rows, use_embeddings=False)

        assert recorded["min_cluster_size"] == 2
        assert recorded["use_embeddings"] is False
        assert recorded["count"] == 3
        # Index groups are mapped back onto the original headline rows.
        assert [[row["id"] for row in group] for group in groups] == [
            [rows[2]["id"], rows[0]["id"]]
        ]
        conn.close()

    def test_runtime_error_when_no_clustering_backend(self, monkeypatch) -> None:
        monkeypatch.setattr(tracker, "_hybrid_cluster_headlines", None)
        monkeypatch.setattr(tracker, "_HAS_SKLEARN", False)
        with pytest.raises(RuntimeError, match="scikit-learn is required"):
            tracker._cluster_headlines([{"id": 1, "title": "Only one", "summary": ""}])

    @pytest.mark.skipif(not tracker._HAS_SKLEARN, reason="scikit-learn not installed")
    def test_sklearn_fallback_clusters_similar_and_keeps_singletons(
        self, monkeypatch
    ) -> None:
        # tracker only binds these names when importing clustering fails;
        # inject them to exercise the fallback path offline.
        from sklearn.cluster import DBSCAN
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer

        monkeypatch.setattr(tracker, "_hybrid_cluster_headlines", None)
        monkeypatch.setattr(tracker, "TfidfVectorizer", TfidfVectorizer, raising=False)
        monkeypatch.setattr(tracker, "TruncatedSVD", TruncatedSVD, raising=False)
        monkeypatch.setattr(tracker, "DBSCAN", DBSCAN, raising=False)

        conn = _make_conn()
        _add_headline(
            conn,
            "http://example.com/eq1",
            "Massive earthquake hits California coast",
            "CNN",
            summary="Massive earthquake hits California coast",
        )
        _add_headline(
            conn,
            "http://example.com/eq2",
            "Earthquake devastates California region",
            "BBC",
            summary="Earthquake devastates California region",
        )
        _add_headline(
            conn,
            "http://example.com/bakery",
            "Local bakery wins community award",
            "NPR",
            summary="Local bakery wins community award",
        )

        groups = tracker._cluster_headlines(_headline_rows(conn))

        flat = [row["url"] for group in groups for row in group]
        assert sorted(flat) == sorted(
            [
                "http://example.com/eq1",
                "http://example.com/eq2",
                "http://example.com/bakery",
            ]
        )
        eq_groups = [g for g in groups if any(r["url"].endswith("eq1") for r in g)]
        assert len(eq_groups) == 1
        assert any(r["url"].endswith("eq2") for r in eq_groups[0])
        bakery_groups = [
            g for g in groups if any(r["url"].endswith("bakery") for r in g)
        ]
        assert len(bakery_groups) == 1
        assert len(bakery_groups[0]) == 1
        conn.close()

    @pytest.mark.skipif(not tracker._HAS_SKLEARN, reason="scikit-learn not installed")
    def test_sklearn_fallback_survives_svd_failure(self, monkeypatch) -> None:
        from sklearn.cluster import DBSCAN
        from sklearn.feature_extraction.text import TfidfVectorizer

        class _BrokenSVD:
            def __init__(self, n_components: int) -> None:
                self.n_components = n_components

            def fit_transform(self, features):
                raise ValueError("SVD is not available")

        monkeypatch.setattr(tracker, "_hybrid_cluster_headlines", None)
        monkeypatch.setattr(tracker, "TfidfVectorizer", TfidfVectorizer, raising=False)
        monkeypatch.setattr(tracker, "DBSCAN", DBSCAN, raising=False)
        monkeypatch.setattr(tracker, "TruncatedSVD", _BrokenSVD, raising=False)

        conn = _make_conn()
        for i in range(2):
            _add_headline(
                conn,
                f"http://example.com/dup-{i}",
                "Identical story title",
                "CNN",
                summary="Identical story title",
            )
        _add_headline(
            conn,
            "http://example.com/other",
            "Local bakery wins community award",
            "NPR",
            summary="Local bakery wins community award",
        )

        # Three docs force the SVD branch (n_comp > 1); the broken SVD must
        # fall back to dense features instead of raising.
        groups = tracker._cluster_headlines(_headline_rows(conn))

        flat = [row["url"] for group in groups for row in group]
        assert len(flat) == 3
        dup_group = next(
            g for g in groups if any(r["url"].endswith("dup-0") for r in g)
        )
        assert len(dup_group) == 2
        assert any(r["url"].endswith("dup-1") for r in dup_group)
        conn.close()


class TestTrackStoriesClusteringPaths:
    """Story creation / reuse / merge branches of track_stories."""

    def test_cluster_creates_story_and_assigns_headlines(self) -> None:
        conn = _make_conn()
        _add_headline(conn, "http://example.com/dup1", "Identical story title", "CNN")
        _add_headline(conn, "http://example.com/dup2", "Identical story title", "BBC")
        _add_headline(
            conn,
            "http://example.com/other",
            "Local bakery wins community award",
            "NPR",
        )

        tracker.track_stories(conn)

        assert db.story_count(conn) == 2
        dup_story = conn.execute(
            "SELECT id, slug FROM stories"
            " WHERE representative_title = 'Identical story title'"
        ).fetchone()
        assert dup_story["slug"] == "identical-story-title"
        assigned = conn.execute(
            "SELECT COUNT(*) AS n FROM headlines WHERE story_id = ?",
            (dup_story["id"],),
        ).fetchone()["n"]
        assert assigned == 2
        other_story = conn.execute(
            "SELECT id FROM stories"
            " WHERE representative_title = 'Local bakery wins community award'"
        ).fetchone()
        assert other_story is not None
        conn.close()

    def test_existing_story_reused_for_new_duplicate_headline(self) -> None:
        conn = _make_conn()
        existing_id = db.create_story(
            conn,
            slug="existing-story",
            title="Existing story",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        conn.commit()
        _add_headline(conn, "http://example.com/dup1", "Identical story title", "CNN")
        _add_headline(conn, "http://example.com/dup2", "Identical story title", "BBC")
        _assign_headline(conn, "http://example.com/dup1", existing_id)

        events = tracker.track_stories(conn)

        assert events == []
        assert db.story_count(conn) == 1
        for url in ("http://example.com/dup1", "http://example.com/dup2"):
            row = conn.execute(
                "SELECT story_id FROM headlines WHERE url = ?", (url,)
            ).fetchone()
            assert row["story_id"] == existing_id
        conn.close()

    def test_merge_event_for_cluster_spanning_two_stories(self) -> None:
        conn = _make_conn()
        first_id = db.create_story(
            conn,
            slug="s-first",
            title="First",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        second_id = db.create_story(
            conn,
            slug="s-second",
            title="Second",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        conn.commit()
        # Cross the assignments so the survivor must be the lowest story id,
        # not the story of the first headline.
        _add_headline(conn, "http://example.com/m1", "Identical story title", "CNN")
        _add_headline(conn, "http://example.com/m2", "Identical story title", "BBC")
        _assign_headline(conn, "http://example.com/m1", second_id)
        _assign_headline(conn, "http://example.com/m2", first_id)

        events = tracker.track_stories(conn)

        assert len(events) == 1
        event = events[0]
        assert event.event_type == "merge"
        assert event.survivor_id == first_id
        assert event.survivor_title == "First"
        assert event.absorbed_ids == [second_id]
        assert event.absorbed_titles == ["Second"]
        assert db.story_count(conn) == 1
        for url in ("http://example.com/m1", "http://example.com/m2"):
            row = conn.execute(
                "SELECT story_id FROM headlines WHERE url = ?", (url,)
            ).fetchone()
            assert row["story_id"] == first_id
        conn.close()

    def test_merge_survivor_title_falls_back_when_story_missing(self) -> None:
        conn = _make_conn()
        first_id = db.create_story(
            conn,
            slug="s-first",
            title="First",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        second_id = db.create_story(
            conn,
            slug="s-second",
            title="Second",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        conn.commit()
        _add_headline(conn, "http://example.com/m1", "Identical story title", "CNN")
        _add_headline(conn, "http://example.com/m2", "Identical story title", "BBC")
        _assign_headline(conn, "http://example.com/m1", first_id)
        _assign_headline(conn, "http://example.com/m2", second_id)
        # Simulate the survivor story being deleted between runs.
        conn.execute("DELETE FROM stories WHERE id = ?", (first_id,))
        conn.commit()

        events = tracker.track_stories(conn)

        assert len(events) == 1
        event = events[0]
        assert event.event_type == "merge"
        assert event.survivor_id == first_id
        assert event.survivor_title == "Story"
        assert event.absorbed_ids == [second_id]
        assert event.absorbed_titles == ["Second"]
        conn.close()

    def test_merge_absorbed_titles_empty_when_all_story_rows_missing(self) -> None:
        conn = _make_conn()
        first_id = db.create_story(
            conn,
            slug="s-first",
            title="First",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        second_id = db.create_story(
            conn,
            slug="s-second",
            title="Second",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
        )
        conn.commit()
        _add_headline(conn, "http://example.com/m1", "Identical story title", "CNN")
        _add_headline(conn, "http://example.com/m2", "Identical story title", "BBC")
        _assign_headline(conn, "http://example.com/m1", first_id)
        _assign_headline(conn, "http://example.com/m2", second_id)
        conn.execute("DELETE FROM stories")
        conn.commit()

        events = tracker.track_stories(conn)

        assert len(events) == 1
        event = events[0]
        assert event.event_type == "merge"
        assert event.survivor_id == first_id
        assert event.survivor_title == "Story"
        assert event.absorbed_ids == [second_id]
        assert event.absorbed_titles == []
        conn.close()

    def test_singleton_story_slug_truncated_to_sixty_chars(self) -> None:
        conn = _make_conn()
        long_title = (
            "Breaking: comprehensive infrastructure bill passes the Senate "
            "after months of debate"
        )
        _add_headline(conn, "http://example.com/long", long_title, "CNN")

        tracker.track_stories(conn)

        story = conn.execute("SELECT slug FROM stories").fetchone()
        assert story["slug"] == slugify(long_title)[:60]
        assert len(story["slug"]) == 60
        conn.close()

    def test_cluster_story_slug_truncated_to_sixty_chars(self) -> None:
        conn = _make_conn()
        long_title = (
            "Exclusive investigation reveals sweeping changes to national "
            "transit policy across the country"
        )
        _add_headline(conn, "http://example.com/long1", long_title, "CNN")
        _add_headline(conn, "http://example.com/long2", long_title, "BBC")

        tracker.track_stories(conn)

        assert db.story_count(conn) == 1
        story = conn.execute("SELECT slug FROM stories").fetchone()
        assert story["slug"] == slugify(long_title)[:60]
        conn.close()

    def test_duplicate_slug_gets_numeric_suffix(self, monkeypatch) -> None:
        conn = _make_conn()
        _add_headline(conn, "http://example.com/dup1", "Same headline title", "CNN")
        _add_headline(conn, "http://example.com/dup2", "Same headline title", "BBC")

        def identity_clusters(headlines, use_embeddings=None):
            # Force two separate clusters despite identical text.
            return [[row] for row in headlines]

        monkeypatch.setattr(tracker, "_cluster_headlines", identity_clusters)
        tracker.track_stories(conn)

        slugs = sorted(row["slug"] for row in conn.execute("SELECT slug FROM stories"))
        assert slugs == ["same-headline-title", "same-headline-title-1"]
        conn.close()


class TestTrackStoriesTimeBoundaries:
    """Lookback window handling inside track_stories."""

    def test_headline_exactly_at_window_boundary_is_tracked(self) -> None:
        conn = _make_conn()
        # The anchor is the newest last_seen (2026-03-10); with cluster_days=7
        # the cutoff is 2026-03-03 and the comparison is inclusive.
        _add_headline(
            conn,
            "http://example.com/a",
            "Senate passes infrastructure bill",
            "CNN",
            first_seen="2026-03-10",
            last_seen="2026-03-10",
        )
        _add_headline(
            conn,
            "http://example.com/b",
            "Researchers discover deep sea creature",
            "BBC",
            first_seen="2026-03-03",
            last_seen="2026-03-03",
        )
        _add_headline(
            conn,
            "http://example.com/c",
            "Storm forces airport closures",
            "NPR",
            first_seen="2026-03-02",
            last_seen="2026-03-02",
        )

        tracker.track_stories(conn, cluster_days=7)

        assert db.story_count(conn) == 2
        for url in ("http://example.com/a", "http://example.com/b"):
            row = conn.execute(
                "SELECT story_id FROM headlines WHERE url = ?", (url,)
            ).fetchone()
            assert row["story_id"] is not None
        row = conn.execute(
            "SELECT story_id FROM headlines WHERE url = 'http://example.com/c'"
        ).fetchone()
        assert row["story_id"] is None
        conn.close()

    def test_window_is_anchored_to_newest_headline_not_today(self) -> None:
        conn = _make_conn()
        _add_headline(
            conn,
            "http://example.com/old1",
            "Archive item from winter summit",
            "CNN",
            first_seen="2020-01-05",
            last_seen="2020-01-05",
        )
        _add_headline(
            conn,
            "http://example.com/old2",
            "Retro computing exhibit opens",
            "BBC",
            first_seen="2020-01-01",
            last_seen="2020-01-01",
        )

        tracker.track_stories(conn, cluster_days=14)

        # Both headlines are within 14 days of the newest last_seen, even
        # though both are years older than today.
        assert db.story_count(conn) == 2
        for url in ("http://example.com/old1", "http://example.com/old2"):
            row = conn.execute(
                "SELECT story_id FROM headlines WHERE url = ?", (url,)
            ).fetchone()
            assert row["story_id"] is not None
        conn.close()

    def test_cluster_days_forwarded_to_recent_headline_query(self, monkeypatch) -> None:
        conn = _make_conn()
        calls: list[dict] = []
        original = db.get_recent_headlines

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        monkeypatch.setattr(db, "get_recent_headlines", spy)
        tracker.track_stories(conn, cluster_days=3)

        assert len(calls) == 1
        assert calls[0]["days"] == 3
        assert calls[0]["max_summary_chars"] == tracker._MAX_CLUSTERING_TEXT_CHARS
        conn.close()


class TestTrackStoriesInputsAndStorage:
    """Argument pass-through and database-level edge cases."""

    def test_use_embeddings_forwarded_to_clustering(self, monkeypatch) -> None:
        conn = _make_conn()
        _add_headline(conn, "http://example.com/u1", "First headline", "CNN")
        _add_headline(conn, "http://example.com/u2", "Second headline", "BBC")

        recorded: list = []

        def fake_cluster(headlines, use_embeddings=None):
            recorded.append(use_embeddings)
            return [[row] for row in headlines]

        monkeypatch.setattr(tracker, "_cluster_headlines", fake_cluster)
        sentinel = object()
        events = tracker.track_stories(conn, use_embeddings=sentinel)

        assert recorded == [sentinel]
        assert events == []
        assert db.story_count(conn) == 2
        conn.close()

    def test_track_stories_persists_to_file_backed_database(self, tmp_path) -> None:
        db_path = tmp_path / "tracker-test.db"
        conn = db.connect(db_path)
        db.init_db(conn)
        _add_headline(conn, "http://example.com/f1", "File backed story", "CNN")
        _add_headline(conn, "http://example.com/f2", "File backed story", "BBC")

        events = tracker.track_stories(conn)
        conn.close()

        assert events == []
        assert db_path.exists()
        reopened = db.connect(db_path)
        try:
            assert db.story_count(reopened) == 1
            story = reopened.execute("SELECT slug FROM stories").fetchone()
            assert story["slug"] == "file-backed-story"
            assigned = reopened.execute(
                "SELECT COUNT(*) AS n FROM headlines WHERE story_id IS NOT NULL"
            ).fetchone()["n"]
            assert assigned == 2
        finally:
            reopened.close()

    def test_track_stories_without_schema_raises(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            with pytest.raises(sqlite3.OperationalError, match="headlines"):
                tracker.track_stories(conn)
        finally:
            conn.close()


class TestStoryEventDefaults:
    """StoryEvent dataclass defaults."""

    def test_absorbed_lists_default_to_independent_empty_lists(self) -> None:
        first = tracker.StoryEvent(
            event_type="split", survivor_id=1, survivor_title="X"
        )
        second = tracker.StoryEvent(
            event_type="split", survivor_id=2, survivor_title="Y"
        )
        assert first.absorbed_ids == []
        assert first.absorbed_titles == []
        first.absorbed_ids.append(3)
        assert second.absorbed_ids == []
