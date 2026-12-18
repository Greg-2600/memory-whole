"""Characterization tests for the extracted legacy HTML UI helpers."""

import datetime as dt
import json
from pathlib import Path

import legacy_ui
import rss_reader


def _sample_cluster() -> dict:
    return {
        "label": "My Story",
        "rep_title": "Big <b>Story</b> & More",
        "score": 4.0,
        "mentions": 2,
        "sources": ["Feed <A>", "Feed B"],
        "start": dt.date(2026, 2, 18),
        "end": dt.date(2026, 2, 19),
        "items": [
            {
                "title": 'Headline <script> & "quotes"',
                "link": "https://example.com/a?x=1&y=2",
                "feed": "Feed <A>",
                "date": "2026-02-18",
            }
        ],
    }


def test_write_calendar_html_returns_without_writing_for_empty_clusters(
    tmp_path: Path,
) -> None:
    out = tmp_path / "calendar_out"

    legacy_ui.write_calendar_html([], out)

    assert not out.exists()


def test_write_calendar_html_renders_populated_calendar_and_event_page(
    tmp_path: Path,
) -> None:
    out = tmp_path / "calendar_out"
    cluster = _sample_cluster()

    legacy_ui.write_calendar_html(
        [cluster],
        out,
        title="Calendar <2026> & More",
        window_days=None,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "<title>Calendar &lt;2026&gt; &amp; More</title>" in calendar
    assert "<h1>Calendar &lt;2026&gt; &amp; More</h1>" in calendar
    # Week starting Monday 2026-02-16.
    assert "2026-02-16" in calendar
    # Event link, data attributes, and two-day span are escaped.
    assert "href='calendar_event_my-story.html'" in calendar
    assert "colspan='2'" in calendar
    assert "data-label='My Story'" in calendar
    assert "data-sources='Feed &lt;A&gt;|Feed B'" in calendar
    assert "title='Feed &lt;A&gt;, Feed B'" in calendar
    assert "window.CLUSTERS = " in calendar

    event = (out / "calendar_event_my-story.html").read_text(encoding="utf-8")
    assert "<title>Big &lt;b&gt;Story&lt;/b&gt; &amp; More</title>" in event
    assert "<h1>Big &lt;b&gt;Story&lt;/b&gt; &amp; More</h1>" in event
    assert "Score: 4.00 — Mentions: 2" in event
    assert 'href="https://example.com/a?x=1&amp;y=2"' in event
    assert "Headline &lt;script&gt; &amp; &quot;quotes&quot;" in event
    assert "Feed &lt;A&gt;" in event
    assert "2026-02-18" in event


def test_write_calendar_html_renders_day_dates_for_empty_weeks(tmp_path: Path) -> None:
    out = tmp_path / "calendar_out"
    clusters = [
        {
            "label": "First",
            "rep_title": "First Story",
            "score": 2.0,
            "mentions": 1,
            "sources": ["Feed A"],
            "start": dt.date(2026, 2, 16),
            "end": dt.date(2026, 2, 16),
            "items": [],
        },
        {
            "label": "Last",
            "rep_title": "Last Story",
            "score": 1.0,
            "mentions": 1,
            "sources": ["Feed B"],
            "start": dt.date(2026, 3, 2),
            "end": dt.date(2026, 3, 2),
            "items": [],
        },
    ]

    legacy_ui.write_calendar_html(clusters, out, window_days=None)

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "2026-02-23" in calendar
    assert "<td>2026-02-23</td>" in calendar
    assert "<td>2026-03-01</td>" in calendar
    assert "href='calendar_event_first.html'" in calendar
    assert "href='calendar_event_last.html'" in calendar


def test_write_calendar_html_full_range_skips_clusters_without_dates(
    tmp_path: Path,
) -> None:
    out = tmp_path / "calendar_out"

    legacy_ui.write_calendar_html(
        [{"label": "Undated", "rep_title": "No date", "score": 1.0}],
        out,
        window_days=None,
    )

    assert not out.exists()


def test_write_review_ui_writes_empty_json_and_template(tmp_path: Path) -> None:
    out = tmp_path / "review_out"

    legacy_ui.write_review_ui([], out)

    assert (out / "review.json").read_text(encoding="utf-8") == "[]"
    review_html = (out / "review.html").read_text(encoding="utf-8")
    assert "<h1>Review Multi-source Stories</h1>" in review_html
    assert "fetch('review.json')" in review_html
    assert "div.className='cluster'" in review_html


def test_write_review_ui_serializes_cluster_data_and_renders_cards(
    tmp_path: Path,
) -> None:
    out = tmp_path / "review_out"
    cluster = _sample_cluster()

    legacy_ui.write_review_ui([cluster], out)

    review_data = json.loads((out / "review.json").read_text(encoding="utf-8"))
    assert review_data == [
        {
            "label": "My Story",
            "rep_title": "Big <b>Story</b> & More",
            "score": 4.0,
            "mentions": 2,
            "sources": ["Feed <A>", "Feed B"],
            "start": "2026-02-18",
            "end": "2026-02-19",
            "items": cluster["items"],
        }
    ]
    raw_json = (out / "review.json").read_text(encoding="utf-8")
    # json.dumps escapes embedded quotes so the payload remains valid JSON.
    assert '\\"quotes\\"' in raw_json

    review_html = (out / "review.html").read_text(encoding="utf-8")
    assert "${c.rep_title}</h3>" in review_html
    assert "c.sources.join(', ')" in review_html
    assert "Score: ${c.score.toFixed(3)}" in review_html
    assert "it.link" in review_html
    # Cluster content is loaded from JSON rather than interpolated into HTML.
    assert cluster["rep_title"] not in review_html


def test_rss_reader_reexports_moved_legacy_ui_symbols() -> None:
    assert rss_reader.write_calendar_html is legacy_ui.write_calendar_html
    assert rss_reader.write_review_ui is legacy_ui.write_review_ui
