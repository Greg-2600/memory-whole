"""Unit tests for the dashboard module."""

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

import dashboard
import db


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    return conn


def _seed_data(conn: sqlite3.Connection) -> None:
    """Insert realistic seed data: multiple headlines across two stories."""
    for i, (url, title, source, pub) in enumerate(
        [
            ("http://a.com/1", "Big earthquake hits coast", "CNN", "2026-03-26"),
            ("http://b.com/1", "Major earthquake on the coast", "BBC", "2026-03-26"),
            (
                "http://c.com/1",
                "Earthquake devastates coastal towns",
                "NPR",
                "2026-03-27",
            ),
            (
                "http://d.com/1",
                "Stock market rallies on earnings",
                "CNBC",
                "2026-03-27",
            ),
            ("http://e.com/1", "Tech earnings drive market surge", "Fox", "2026-03-27"),
        ]
    ):
        db.upsert_headline(
            conn,
            url=url,
            title=title,
            source=source,
            published_at=pub,
            first_seen=pub,
            last_seen="2026-03-27",
            summary=f"Summary of: {title}",
        )

    # Create two stories and assign headlines
    s1 = db.create_story(
        conn,
        slug="earthquake",
        title="Earthquake hits coast",
        first_seen="2026-03-26",
        last_seen="2026-03-27",
    )
    s2 = db.create_story(
        conn,
        slug="stock-market",
        title="Stock market rallies",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )

    headlines = conn.execute("SELECT id, url FROM headlines ORDER BY id").fetchall()
    for h in headlines[:3]:
        db.assign_headline_to_story(conn, h["id"], s1)
    for h in headlines[3:]:
        db.assign_headline_to_story(conn, h["id"], s2)

    # Refresh story metadata
    db.refresh_story(conn, s1)
    db.refresh_story(conn, s2)

    # Create snapshots
    db.update_daily_snapshots(conn, today="2026-03-27")

    # Set statuses
    conn.execute("UPDATE stories SET status = 'active' WHERE id = ?", (s1,))
    conn.execute("UPDATE stories SET status = 'active' WHERE id = ?", (s2,))
    conn.commit()


class TestDashboardGenerate(unittest.TestCase):
    """Tests that dashboard.generate produces output files."""

    def test_generates_index_html(self) -> None:
        conn = _make_conn()
        _seed_data(conn)

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            index = outdir / "index.html"
            self.assertTrue(index.exists(), "index.html should be generated")

            content = index.read_text(encoding="utf-8")
            self.assertIn("Memory Whole", content)
            self.assertIn("Top Stories", content)
            self.assertIn("Disappeared", content)

        conn.close()

    def test_generates_story_detail_pages(self) -> None:
        conn = _make_conn()
        _seed_data(conn)

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            # Should have at least one story_*.html file
            story_files = list(outdir.glob("story_*.html"))
            self.assertTrue(
                len(story_files) >= 1,
                "At least one story detail page should be generated",
            )

            # Verify detail page content
            content = story_files[0].read_text(encoding="utf-8")
            self.assertIn("<html", content)

        conn.close()

    def test_empty_db_still_generates(self) -> None:
        conn = _make_conn()

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            index = outdir / "index.html"
            self.assertTrue(index.exists())

        conn.close()

    def test_dashboard_has_all_seven_tabs(self) -> None:
        conn = _make_conn()
        _seed_data(conn)

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            content = (outdir / "index.html").read_text(encoding="utf-8")
            for tab in [
                "Top Stories",
                "Disappeared",
                "Silence",
                "Framing",
                "Timeline",
                "Sources",
                "Feeds",
            ]:
                self.assertIn(tab, content, f"Tab '{tab}' missing from dashboard")

        conn.close()

    def test_dashboard_has_dark_mode_toggle(self) -> None:
        conn = _make_conn()
        _seed_data(conn)

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            content = (outdir / "index.html").read_text(encoding="utf-8")
            self.assertIn("themeToggle", content)
            self.assertIn("mw-theme", content)
            self.assertIn("dark-mode", content)

        conn.close()

    def test_dashboard_has_mobile_responsive_css(self) -> None:
        conn = _make_conn()

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            content = (outdir / "index.html").read_text(encoding="utf-8")
            self.assertIn("max-width:768px", content)
            self.assertIn("max-width:480px", content)

        conn.close()

    def test_dashboard_defaults_to_multi_source_filter(self) -> None:
        conn = _make_conn()
        _seed_data(conn)

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir)

            content = (outdir / "index.html").read_text(encoding="utf-8")
            self.assertIn('id="multiOnly" checked', content)
            self.assertIn("applyFilters();", content)

        conn.close()

    def test_dashboard_accepts_feed_health(self) -> None:
        from fetcher import FeedHealth

        conn = _make_conn()
        _seed_data(conn)

        health = [
            FeedHealth(name="CNN", url="https://cnn.com/rss", ok=True, items_fetched=5),
            FeedHealth(
                name="Bad Feed",
                url="https://bad.com/rss",
                ok=False,
                error="Timeout",
            ),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            outdir = Path(tmpdir)
            dashboard.generate(conn, outdir, feed_health=health)

            content = (outdir / "index.html").read_text(encoding="utf-8")
            self.assertIn("Feed Health", content)
            self.assertIn("CNN", content)
            self.assertIn("Bad Feed", content)

        conn.close()

    def test_velocity_badge_function(self) -> None:
        # Test the velocity badge HTML helper directly
        badge = dashboard._velocity_badge("rising")
        self.assertIn("rising", badge)
        self.assertIn("vel-badge", badge)

        badge_empty = dashboard._velocity_badge("")
        self.assertEqual(badge_empty, "")

        badge_steady = dashboard._velocity_badge("steady")
        self.assertEqual(badge_steady, "")

    def test_sparkline_helper(self) -> None:
        # Test _sparkline with various counts
        sp = dashboard._sparkline([1, 5, 3, 10])
        self.assertIn("<svg", sp)
        self.assertIn("polyline", sp)

        sp_empty = dashboard._sparkline([])
        self.assertIn("<svg", sp_empty)

        sp_single = dashboard._sparkline([5])
        self.assertIn("<svg", sp_single)

    def test_status_badge_helper(self) -> None:
        self.assertIn("active", dashboard._status_badge("active"))
        self.assertIn("fading", dashboard._status_badge("fading"))
        self.assertIn("gone", dashboard._status_badge("gone"))
        self.assertIn("gone", dashboard._status_badge("other"))

    def test_days_active_helper(self) -> None:
        class FakeStory:
            def __init__(self, first, last):
                self._data = {"first_seen": first, "last_seen": last}

            def __getitem__(self, key):
                return self._data[key]

        self.assertEqual(
            dashboard._days_active(FakeStory("2026-03-27", "2026-03-27")), "1d active"
        )
        self.assertEqual(
            dashboard._days_active(FakeStory("2026-03-25", "2026-03-27")), "3d active"
        )
        self.assertEqual(dashboard._days_active(FakeStory("", "")), "")

    def test_source_pills_helper(self) -> None:
        pills = dashboard._source_pills(
            ["CNN", "BBC", "NPR", "Fox", "CNBC", "Reuters", "AP"], limit=3
        )
        self.assertIn("CNN", pills)
        self.assertIn("BBC", pills)
        self.assertIn("NPR", pills)
        self.assertIn("+4 more", pills)

        pills_small = dashboard._source_pills(["CNN", "BBC"], limit=5)
        self.assertIn("CNN", pills_small)
        self.assertIn("BBC", pills_small)
        self.assertNotIn("+", pills_small)

    def test_sentiment_bg_helper(self) -> None:
        self.assertIn("rgba", dashboard._sentiment_bg(0.8))
        self.assertIn("rgba", dashboard._sentiment_bg(-0.8))
        self.assertEqual(dashboard._sentiment_bg(0.0), "transparent")

    def test_dashboard_edge_cases_and_helpers(self) -> None:
        """Cover empty data, missing optional fields, and boundary values in dashboard helpers."""
        # 1. _sparkline boundary values
        self.assertIn("<svg", dashboard._sparkline([]))
        self.assertIn("<svg", dashboard._sparkline([0, 0, 0]))
        self.assertIn("<svg", dashboard._sparkline([10]))

        # 2. _days_active boundary values (invalid ISO format dates)
        class BadStory:
            def __init__(self, first, last):
                self._data = {"first_seen": first, "last_seen": last}

            def __getitem__(self, key):
                return self._data[key]

        self.assertEqual(
            dashboard._days_active(BadStory("not-a-date", "2026-03-27")), ""
        )
        self.assertEqual(dashboard._days_active(BadStory("2026-03-25", "")), "")

        # 3. _velocity_badge boundary/unrecognized states
        self.assertIn("cooling", dashboard._velocity_badge("cooling"))
        self.assertIn("falling", dashboard._velocity_badge("falling"))
        self.assertIn("new", dashboard._velocity_badge("new"))
        self.assertEqual(dashboard._velocity_badge("unknown"), "")

        # 4. _source_pills empty or missing sources
        self.assertEqual(dashboard._source_pills([]), "")
        pills_named = dashboard._source_pills(
            ["CNN (Left)", "Fox News (Right)"], limit=1
        )
        self.assertIn("CNN", pills_named)
        self.assertIn("+1 more", pills_named)

        # 5. _sentiment_bg boundary values
        self.assertEqual(dashboard._sentiment_bg(0.3), "rgba(34,197,94,0.12)")
        self.assertEqual(dashboard._sentiment_bg(0.1), "rgba(34,197,94,0.06)")
        self.assertEqual(dashboard._sentiment_bg(-0.3), "rgba(239,68,68,0.12)")
        self.assertEqual(dashboard._sentiment_bg(-0.1), "rgba(239,68,68,0.06)")
        self.assertEqual(dashboard._sentiment_bg(0.02), "transparent")

        # 6. _framing_hl_list empty headlines
        self.assertEqual(
            dashboard._framing_hl_list([]), '<span class="empty">None</span>'
        )

        # 7. _sample_extreme helper
        extreme_small = dashboard._sample_extreme([("CNN", "Title 1", 0.1)], 4)
        self.assertEqual(len(extreme_small), 1)

        # 8. _render_top_stories with empty list
        self.assertIn(
            "No active stories yet", dashboard._render_top_stories([], {}, {})
        )

        # 9. _render_silence_gaps empty
        self.assertIn("No silence gaps detected", dashboard._render_silence_gaps([]))

        # 10. _render_framing empty
        self.assertIn("No framing divergences detected", dashboard._render_framing([]))

        # 11. _render_heatmap empty
        self.assertIn(
            "No data yet", dashboard._render_heatmap([], {}, date(2026, 3, 27), 30)
        )

        # 12. _render_source_matrix empty
        self.assertIn(
            "Not enough data for source matrix",
            dashboard._render_source_matrix([], {}, []),
        )

        # 13. _render_feed_health empty
        self.assertIn("No feed health data", dashboard._render_feed_health([]))


if __name__ == "__main__":
    unittest.main()


def test_generate_writes_index_chunks_incrementally(tmp_path, monkeypatch):
    """Dashboard HTML chunks should be written as they are produced."""
    conn = _make_conn()
    _seed_data(conn)
    index_path = tmp_path / "index.html"
    writes = []
    real_open = Path.open

    class TrackingFile:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            self._handle.__enter__()
            return self

        def __exit__(self, *exc):
            return self._handle.__exit__(*exc)

        def write(self, chunk):
            writes.append(chunk)
            return self._handle.write(chunk)

    def patched_open(self, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        if self == index_path and args and args[0] == "w":
            return TrackingFile(handle)
        return handle

    observed = []

    def fake_chunks(*args, **kwargs):
        yield "<!doctype html><html><body>"
        observed.append(list(writes))
        yield "streamed</body></html>"

    monkeypatch.setattr(dashboard, "_iter_page_chunks", fake_chunks)
    monkeypatch.setattr(Path, "open", patched_open)

    dashboard.generate(conn, tmp_path)
    conn.close()

    assert observed == [["<!doctype html><html><body>"]]
    assert writes == ["<!doctype html><html><body>", "streamed</body></html>"]
    assert (
        index_path.read_text(encoding="utf-8")
        == "<!doctype html><html><body>streamed</body></html>"
    )


def test_story_page_streams_headlines_without_full_fetch(tmp_path, monkeypatch):
    """Story pages should stream lazy headline rows straight to disk."""
    conn = _make_conn()
    _seed_data(conn)
    story = conn.execute("SELECT * FROM stories ORDER BY id LIMIT 1").fetchone()
    page_path = tmp_path / f"story_{story['id']}.html"
    writes = []
    real_open = Path.open

    class TrackingFile:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            self._handle.__enter__()
            return self

        def __exit__(self, *exc):
            return self._handle.__exit__(*exc)

        def write(self, chunk):
            writes.append(chunk)
            return self._handle.write(chunk)

    def patched_open(self, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        if self == page_path and args and args[0] == "w":
            return TrackingFile(handle)
        return handle

    def fail_full_fetch(*args, **kwargs):
        raise AssertionError("story page should not load all headline rows")

    monkeypatch.setattr(db, "get_story_headlines", fail_full_fetch)
    monkeypatch.setattr(Path, "open", patched_open)

    dashboard._write_story_page(conn, story, tmp_path, [0] * 30)
    conn.close()

    # Header, one write per headline row, and footer.
    assert len(writes) >= 4
    content = page_path.read_text(encoding="utf-8")
    assert "3 headlines" in content
    assert "Big earthquake hits coast" in content


def test_framing_config_handling(tmp_path, monkeypatch):
    """dashboard.generate should respect framing config (enabled=False, custom thresholds/lookback)."""
    conn = _make_conn()
    _seed_data(conn)

    called_args = {}

    def mock_analyze_framing(
        conn, *, min_sources, min_divergence, lookback_days, reference_date=None
    ):
        called_args["min_sources"] = min_sources
        called_args["min_divergence"] = min_divergence
        called_args["lookback_days"] = lookback_days
        return []

    monkeypatch.setattr(dashboard, "analyze_framing", mock_analyze_framing)

    # 1. Default config (omitted framing block): should use framing.py defaults (3, 0.25, 14)
    dashboard.generate(conn, tmp_path, config={})
    assert called_args == {
        "min_sources": 3,
        "min_divergence": 0.25,
        "lookback_days": 14,
    }

    # 2. Custom config values
    dashboard.generate(
        conn,
        tmp_path,
        config={
            "framing": {
                "enabled": True,
                "min_sources": 5,
                "min_divergence": 0.4,
                "lookback_days": 21,
            }
        },
    )
    assert called_args == {"min_sources": 5, "min_divergence": 0.4, "lookback_days": 21}

    # 3. Disabled framing: should skip analyze_framing entirely
    called_args.clear()
    dashboard.generate(
        conn,
        tmp_path,
        config={"framing": {"enabled": False}},
    )
    assert called_args == {}

    conn.close()


def test_story_page_sanitizes_feed_link_schemes(tmp_path):
    """Story detail pages must only render http(s) feed links as hrefs."""
    conn = _make_conn()
    for url, title in [
        ("javascript:alert(1)", "JS payload headline"),
        ("JaVaScRiPt:alert(2)", "Mixed case JS headline"),
        ("data:text/html,<script>alert(3)</script>", "Data payload headline"),
        ("https://example.com/ok?a=1&b=2", "Safe HTTPS headline"),
        ("http://example.com/plain", "Safe HTTP headline"),
    ]:
        db.upsert_headline(
            conn,
            url=url,
            title=title,
            source="CNN",
            published_at="2026-03-27",
            first_seen="2026-03-27",
            last_seen="2026-03-27",
            summary=f"Summary of: {title}",
        )

    story_id = db.create_story(
        conn,
        slug="crafted-links",
        title="Crafted links",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    headline_rows = conn.execute("SELECT id FROM headlines ORDER BY id").fetchall()
    for row in headline_rows:
        db.assign_headline_to_story(conn, row["id"], story_id)
    db.refresh_story(conn, story_id)
    conn.commit()
    story = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()

    dashboard._write_story_page(conn, story, tmp_path, [0] * 30)
    content = (tmp_path / f"story_{story_id}.html").read_text(encoding="utf-8")

    assert 'href="javascript:' not in content
    assert 'href="data:' not in content
    assert 'href="https://example.com/ok?a=1&amp;b=2"' in content
    assert 'href="http://example.com/plain"' in content
    assert content.count('href="#"') == 3
    conn.close()


def test_generate_removes_stale_story_pages(tmp_path):
    """Obsolete story_*.html pages should be removed on the next generate."""
    conn = _make_conn()
    _seed_data(conn)
    story_ids = [
        row["id"]
        for row in conn.execute("SELECT id FROM stories ORDER BY id").fetchall()
    ]
    assert len(story_ids) == 2

    dashboard.generate(conn, tmp_path)
    for sid in story_ids:
        assert (tmp_path / f"story_{sid}.html").exists()

    # A leftover page from an earlier run and unrelated output must be handled
    # independently: only stale story_*.html pages are removed.
    stale_page = tmp_path / "story_9999.html"
    stale_page.write_text("<html>stale</html>", encoding="utf-8")
    unrelated = tmp_path / "notes.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    dashboard.generate(conn, tmp_path)
    assert not stale_page.exists()
    assert unrelated.exists()
    for sid in story_ids:
        assert (tmp_path / f"story_{sid}.html").exists()

    # Merging absorbs one story; its page should disappear on regeneration.
    survivor_id = db.merge_stories(conn, story_ids)
    conn.commit()
    dashboard.generate(conn, tmp_path)
    assert survivor_id == story_ids[0]
    assert (tmp_path / f"story_{survivor_id}.html").exists()
    assert not (tmp_path / f"story_{story_ids[1]}.html").exists()
    conn.close()


def test_story_page_excludes_artifact_pseudo_sources(tmp_path):
    """Legacy digest pseudo-sources must not render as outlets or headlines."""
    conn = _make_conn()
    db.upsert_headline(
        conn,
        url="https://example.com/real",
        title="Real outlet headline from CNN",
        source="CNN",
        published_at="2026-03-27",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
        summary="Real summary",
    )
    db.upsert_headline(
        conn,
        url="https://example.com/artifact",
        title="Digest artifact headline",
        source=f"{db.ARTIFACT_SOURCE_PREFIX} - 2026-03-27",
        published_at="2026-03-27",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
        summary="Artifact summary",
    )
    story_id = db.create_story(
        conn,
        slug="artifact-filtering",
        title="Artifact filtering",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    rows = conn.execute("SELECT id FROM headlines ORDER BY id").fetchall()
    for row in rows:
        db.assign_headline_to_story(conn, row["id"], story_id)
    db.refresh_story(conn, story_id)
    conn.commit()

    dashboard.generate(conn, tmp_path)
    content = (tmp_path / f"story_{story_id}.html").read_text(encoding="utf-8")

    assert "Real outlet headline from CNN" in content
    assert "CNN" in content
    assert "1 headline" in content
    assert db.ARTIFACT_SOURCE_PREFIX not in content
    assert "Digest artifact headline" not in content
    conn.close()
