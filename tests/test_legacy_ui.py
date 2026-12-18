"""Characterization tests for the extracted legacy HTML UI helpers."""

import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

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
    assert "heading.textContent = c.rep_title || ''" in review_html
    assert "(c.sources||[]).join(', ')" in review_html
    assert "Number(c.score||0).toFixed(3)" in review_html
    assert "a.href = safeUrl(it.link)" in review_html
    # Cluster content is loaded from JSON rather than interpolated into HTML.
    assert cluster["rep_title"] not in review_html


def test_write_calendar_html_escapes_script_breakout_and_sanitizes_links(
    tmp_path: Path,
) -> None:
    out = tmp_path / "calendar_out"
    cluster = {
        "label": "Crafted",
        "rep_title": "Crafted </script><script>alert(1)</script>",
        "score": 5.0,
        "mentions": 1,
        "sources": ["Feed <A>"],
        "start": dt.date(2026, 2, 18),
        "end": dt.date(2026, 2, 18),
        "items": [
            {
                "title": "JS link",
                "link": "javascript:alert(1)",
                "feed": "Feed",
                "date": "2026-02-18",
            },
            {
                "title": "Mixed case JS link",
                "link": "JaVaScRiPt:alert(1)",
                "feed": "Feed",
                "date": "2026-02-18",
            },
            {
                "title": "Data link",
                "link": "data:text/html,<script>alert(1)</script>",
                "feed": "Feed",
                "date": "2026-02-18",
            },
            {
                "title": "Safe link\u2028separator",
                "link": "https://example.com/safe?a=1&b=2",
                "feed": "Feed",
                "date": "2026-02-18",
            },
        ],
    }

    legacy_ui.write_calendar_html([cluster], out, window_days=None)

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # Only the three real script elements may close with </script>.
    assert calendar.count("</script>") == 3
    assert (
        "\\u003c/script\\u003e\\u003cscript\\u003ealert(1)\\u003c/script\\u003e"
        in calendar
    )
    assert "\u2028" not in calendar
    assert "\\u2028" in calendar

    event = (out / "calendar_event_crafted.html").read_text(encoding="utf-8")
    assert 'href="javascript:' not in event
    assert 'href="data:' not in event
    assert 'href="https://example.com/safe?a=1&amp;b=2"' in event


def test_write_review_ui_escapes_feed_content_and_sanitizes_links(
    tmp_path: Path,
) -> None:
    out = tmp_path / "review_out"
    cluster = _sample_cluster()
    cluster["rep_title"] = "XSS <img src=x onerror=alert(1)>"
    cluster["sources"] = ["<script>alert(2)</script>", "Feed B"]
    cluster["items"] = [
        {
            "title": "<img src=x onerror=alert(3)>",
            "link": "javascript:alert(4)",
            "feed": "Feed <script>alert(5)</script>",
            "date": "2026-02-18",
        },
        {
            "title": "Mixed case",
            "link": "JaVaScRiPt:alert(6)",
            "feed": "Feed B",
            "date": "2026-02-18",
        },
        {
            "title": "Safe",
            "link": "https://example.com/ok",
            "feed": "Feed B",
            "date": "2026-02-18",
        },
    ]

    legacy_ui.write_review_ui([cluster], out)

    review_html = (out / "review.html").read_text(encoding="utf-8")
    # Feed-supplied titles/sources are rendered via textContent, and links are
    # assigned after allowlisting their scheme rather than interpolated into
    # innerHTML.
    assert "c.rep_title}</h3>" not in review_html
    assert "li.innerHTML" not in review_html
    assert "heading.textContent = c.rep_title || ''" in review_html
    assert "meta.textContent =" in review_html
    assert "a.href = safeUrl(it.link)" in review_html
    assert "it.title || it.link" in review_html
    assert cluster["rep_title"] not in review_html
    assert "javascript:alert(4)" not in review_html

    review_json = (out / "review.json").read_text(encoding="utf-8")
    review_data = json.loads(review_json)
    assert review_data[0]["items"][0]["link"] == "#"
    assert review_data[0]["items"][1]["link"] == "#"
    assert review_data[0]["items"][2]["link"] == "https://example.com/ok"
    assert "javascript:" not in review_json


def _extract_inline_scripts(html: str) -> list[str]:
    return re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.DOTALL)


def test_write_calendar_html_emits_valid_sort_option_values_and_escape_mapping(
    tmp_path: Path,
) -> None:
    out = tmp_path / "calendar_out"
    legacy_ui.write_calendar_html([_sample_cluster()], out, window_days=None)

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    control_script = next(
        script
        for script in _extract_inline_scripts(calendar)
        if "sortSelect" in script and "escapeHtml" in script
    )

    # Options use DOM APIs and quoted values instead of a broken single-quoted
    # innerHTML assignment.
    assert "sortSelect.innerHTML =" not in control_script
    assert "createElement('option')" in control_script
    assert "['score','mentions','date']" in control_script
    assert "opt.value = v;" in control_script
    assert "opt.textContent = 'Sort: ' + v;" in control_script

    # The apostrophe map entry is valid JS and escapes single quotes rather
    # than using the malformed ''':'&#39;' entry.
    assert "\"'\":'&#39;'" in control_script
    assert "''':'&#39;'" not in control_script


def test_write_calendar_html_inline_scripts_parse_when_node_available(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")

    out = tmp_path / "calendar_out"
    legacy_ui.write_calendar_html([_sample_cluster()], out, window_days=None)

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    for index, script in enumerate(_extract_inline_scripts(calendar)):
        script_path = tmp_path / f"inline_{index}.js"
        script_path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            [node, "--check", str(script_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_rss_reader_reexports_moved_legacy_ui_symbols() -> None:
    assert rss_reader.write_calendar_html is legacy_ui.write_calendar_html
    assert rss_reader.write_review_ui is legacy_ui.write_review_ui
