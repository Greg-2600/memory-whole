"""Edge-case coverage for the legacy detection helpers.

Complements tests/test_detect.py (and the streaming tests in
tests/test_from_markdown.py) by pinning behavior around empty and
text-less inputs, malformed entries with missing fields, date fallbacks,
singleton results, ``min_cluster_size`` boundaries, representative-title
and scoring rules, the missing-scikit-learn error, and calendar output
edge cases (no clusters, undated clusters, nested output directories).

All tests run offline on the deterministic TF-IDF path. Grouping
assertions rely on exact-title bucketing, single-entry inputs, or mocked
cluster discovery so they never depend on embedding models, cached model
weights, or vectorizer internals.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

import rss_reader
from rss_reader import detect_important_clusters, write_calendar_html


@pytest.fixture(autouse=True)
def _force_tfidf_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the deterministic TF-IDF path for every test in this module."""
    monkeypatch.setenv("MW_USE_EMBEDDINGS", "0")


def _parsed(day: dt.date, hour: int = 12) -> tuple[int, ...]:
    """Build a ``published_parsed`` time tuple for ``day``."""
    return (day.year, day.month, day.day, hour, 0, 0, 0, 0, 0)


def test_detect_empty_input_returns_no_clusters() -> None:
    """Both an empty list and an exhausted empty iterator yield no clusters."""
    assert detect_important_clusters([]) == []
    assert detect_important_clusters(iter([])) == []


def test_detect_entries_without_text_return_no_clusters() -> None:
    """Entries with no title or body text never reach clustering."""
    entries = [
        {"link": "https://a.example/1", "_feed_name": "Feed A"},
        {"title": "", "summary": "   ", "_feed_name": "Feed B"},
        {},
        # Empty content containers carry no text either.
        {"title": "", "content": [], "_feed_name": "Feed C"},
        {"title": "", "content": [{}], "_feed_name": "Feed D"},
    ]
    assert detect_important_clusters(entries) == []


def test_detect_none_valued_fields_degrade_to_empty_strings() -> None:
    """None-valued fields are treated like missing ones, not crashes."""
    entries = [
        {"title": None, "summary": None, "link": None, "_feed_name": None},
        {
            "title": "City council approves new transit budget",
            "summary": "Vote follows months of debate.",
            "_feed_name": "Feed B",
            "link": "https://b.example/2",
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 2
    assert sorted(c["items"][0]["feed"] for c in clusters) == ["", "Feed B"]
    malformed = next(c for c in clusters if c["items"][0]["feed"] == "")
    assert malformed["mentions"] == 1
    assert malformed["items"][0] == {
        "title": "",
        "link": "",
        "feed": "",
        "date": None,
    }


def test_detect_entries_without_dates_report_missing_date_fields() -> None:
    """Without any timestamps, clusters still form with null date fields."""
    entries = [
        {
            "title": "River floods valley",
            "summary": "Heavy rain swells the river past its banks.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
        },
        {
            "title": "River floods valley",
            "summary": "Thousands evacuate the low-lying districts.",
            "link": "https://b.example/2",
            "_feed_name": "Feed B",
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["mentions"] == 2
    assert cluster["start"] is None
    assert cluster["end"] is None
    assert cluster["persistence_days"] == 1
    assert cluster["velocity"] == 2.0
    assert [item["date"] for item in cluster["items"]] == [None, None]


def test_detect_partial_dates_use_dated_members_for_window() -> None:
    """A single dated member anchors the window; undated items stay null."""
    entries = [
        {
            "title": "Metro bridge repair begins",
            "summary": "Crews close one lane for inspections.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 9),
        },
        {
            "title": "Metro bridge repair begins",
            "summary": "Officials estimate the project will take a year.",
            "link": "https://b.example/2",
            "_feed_name": "Feed B",
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["start"] == dt.date(2026, 2, 18)
    assert cluster["end"] == dt.date(2026, 2, 18)
    assert cluster["persistence_days"] == 1
    # velocity divides by the one-day persistence even with two mentions.
    assert cluster["velocity"] == 2.0
    assert [item["date"] for item in cluster["items"]] == ["2026-02-18", None]


def test_detect_invalid_published_parsed_falls_back_to_updated_parsed() -> None:
    """Unparseable published_parsed values fall through to updated_parsed."""
    entries = [
        {
            "title": "Transit strike enters day two",
            "summary": "Commuters face longer waits.",
            "published_parsed": (2026, 13, 1, 0, 0, 0, 0, 0, 0),
            "updated_parsed": _parsed(dt.date(2026, 2, 18), 8),
            "_feed_name": "Feed A",
            "link": "https://a.example/1",
        },
        {
            "title": "Transit strike enters day two",
            "summary": "Union rejects the latest offer.",
            "published_parsed": (2026, 2, 99, 0, 0, 0, 0, 0, 0),
            "updated_parsed": _parsed(dt.date(2026, 2, 19), 8),
            "_feed_name": "Feed B",
            "link": "https://b.example/2",
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["start"] == dt.date(2026, 2, 18)
    assert cluster["end"] == dt.date(2026, 2, 19)
    assert [item["date"] for item in cluster["items"]] == [
        "2026-02-18",
        "2026-02-19",
    ]


def test_detect_single_entry_forms_singleton_cluster() -> None:
    """A lone entry is returned as its own mentions=1 cluster."""
    entries = [
        {
            "title": "Company recalls peanut butter jars",
            "summary": "Regulators cite a possible salmonella risk.",
            "link": "https://c.example/3",
            "_feed_name": "Feed C",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 11),
        }
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["mentions"] == 1
    assert cluster["sources"] == ["Feed C"]
    assert len(cluster["items"]) == 1


def test_detect_every_entry_is_represented_in_clusters() -> None:
    """No input entry is dropped, however unrelated items group together."""
    entries = [
        {
            "title": "Harbor festival draws crowds",
            "summary": "Boats line the marina for the weekend.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 9),
        },
        {
            "title": "Harbor festival draws crowds",
            "summary": "Organizers expect thousands of visitors.",
            "link": "https://b.example/2",
            "_feed_name": "Feed B",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 10),
        },
        {
            "title": "Housing starts jump in suburban counties",
            "summary": "Builders cite strong demand for single-family homes.",
            "link": "https://c.example/3",
            "_feed_name": "Feed C",
            "published_parsed": _parsed(dt.date(2026, 2, 19), 8),
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    links = [item["link"] for cluster in clusters for item in cluster["items"]]
    assert sorted(links) == sorted(entry["link"] for entry in entries)
    assert sum(cluster["mentions"] for cluster in clusters) == len(entries)


@pytest.mark.parametrize("min_cluster_size", [0, 1])
def test_detect_tiny_min_cluster_size_keeps_singletons(
    min_cluster_size: int,
) -> None:
    """A min_cluster_size at or below one keeps dissimilar items apart."""
    entries = [
        {
            "title": "Senate passes annual budget bill",
            "summary": "Lawmakers approve spending.",
            "_feed_name": "Feed A",
        },
        {
            "title": "Company recalls peanut butter jars",
            "summary": "Regulators cite salmonella risk.",
            "_feed_name": "Feed B",
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=min_cluster_size)
    assert len(clusters) == 2
    assert all(cluster["mentions"] == 1 for cluster in clusters)


def test_detect_min_cluster_size_above_group_size_keeps_group() -> None:
    """Exact-title groups survive a min_cluster_size larger than the group."""
    day = dt.date(2026, 2, 18)
    summaries = (
        "Coastal residents rode out the shaking as inspectors checked port "
        "facilities for damage.",
        "Rail operators suspended mountain track service pending a full "
        "review of the lines.",
        "Volunteers distributed water and blankets to families sheltering in "
        "gymnasiums overnight.",
    )
    entries = [
        {
            "title": "Quake rattles coastal towns",
            "summary": summary,
            "link": f"https://{name}.example/1",
            "_feed_name": f"Feed {name}",
            "published_parsed": _parsed(day + dt.timedelta(days=offset), 8),
        }
        for offset, (name, summary) in enumerate(
            zip(("a", "b", "c"), summaries, strict=True)
        )
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=10)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["mentions"] == 3
    assert len(cluster["sources"]) == 3
    assert cluster["start"] == day
    assert cluster["end"] == day + dt.timedelta(days=2)
    assert cluster["persistence_days"] == 3
    assert cluster["velocity"] == 1.0


def test_detect_rep_title_prefers_longest_title_in_cluster() -> None:
    """The representative title is the longest raw title in the cluster."""
    entries = [
        {
            "title": "Breaking: River floods valley",
            "summary": "Emergency crews deploy sandbags along the bank.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 9),
        },
        {
            "title": "River floods valley",
            "summary": "Residents move to higher ground.",
            "link": "https://b.example/2",
            "_feed_name": "Feed B",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 10),
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    assert clusters[0]["mentions"] == 2
    assert clusters[0]["rep_title"] == "Breaking: River floods valley"


def test_detect_missing_title_falls_back_to_multiple_reports() -> None:
    """A title-less entry still clusters and gets the fallback label."""
    entries = [
        {
            "summary": "Markets rallied sharply on rate hopes.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
        }
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    assert clusters[0]["mentions"] == 1
    assert clusters[0]["rep_title"] == "Multiple reports"


def test_detect_uses_feed_url_when_feed_name_missing() -> None:
    """The feed identity falls back to _feed_url for the sources list."""
    entries = [
        {
            "title": "Wildfire forces evacuations",
            "summary": "Dry winds push flames toward town.",
            "_feed_name": "Feed A",
            "link": "https://a.example/1",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 9),
        },
        {
            "title": "Wildfire forces evacuations",
            "summary": "Buses carry residents out of the burn zone.",
            "_feed_url": "https://wire.example/feed",
            "link": "https://b.example/2",
            "published_parsed": _parsed(dt.date(2026, 2, 19), 10),
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(clusters) == 1
    assert set(clusters[0]["sources"]) == {"Feed A", "https://wire.example/feed"}


def test_detect_scores_and_sorts_clusters_by_score(monkeypatch) -> None:
    """Scoring weights cross-source multi-day stories above singletons."""
    captured: list[dict[str, Any]] = []

    def fake_cluster_entries(items, **kwargs):
        captured.extend(items)
        return [[0, 1], [2]]

    monkeypatch.setattr(rss_reader, "_cluster_entries", fake_cluster_entries)
    entries = [
        {
            "title": "Central bank raises interest rates",
            "summary": "Policymakers vote unanimously to tighten.",
            "link": "https://a.example/1",
            "_feed_name": "Feed A",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 9),
        },
        {
            "title": "Central bank raises interest rates",
            "summary": "Markets react within minutes of the news.",
            "link": "https://b.example/2",
            "_feed_name": "Feed B",
            "published_parsed": _parsed(dt.date(2026, 2, 19), 9),
        },
        {
            "title": "Local bakery wins national baking prize",
            "summary": "Judges praised the sourdough entry.",
            "link": "https://c.example/3",
            "_feed_name": "Feed C",
            "published_parsed": _parsed(dt.date(2026, 2, 18), 10),
        },
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert len(captured) == 3
    assert len(clusters) == 2
    top, bottom = clusters
    assert top["mentions"] == 2
    assert set(top["sources"]) == {"Feed A", "Feed B"}
    assert top["start"] == dt.date(2026, 2, 18)
    assert top["end"] == dt.date(2026, 2, 19)
    assert top["persistence_days"] == 2
    assert top["velocity"] == 1.0
    assert top["rep_title"] == "Central bank raises interest rates"
    assert [item["date"] for item in top["items"]] == ["2026-02-18", "2026-02-19"]
    assert bottom["mentions"] == 1
    assert top["score"] > bottom["score"]
    # Results stay sorted by score, descending.
    assert clusters == sorted(clusters, key=lambda c: c["score"], reverse=True)


def test_detect_uses_content_then_summary_then_description(monkeypatch) -> None:
    """Body text prefers content[0].value, then summary, then description."""
    captured: list[dict[str, Any]] = []

    def fake_cluster_entries(items, **kwargs):
        captured.extend(items)
        return [[0, 1, 2, 3, 4, 5]]

    monkeypatch.setattr(rss_reader, "_cluster_entries", fake_cluster_entries)
    entries = [
        {
            "title": "A",
            "summary": "summary A",
            "description": "description A",
            "content": [{"value": "content A"}],
        },
        {"title": "B", "summary": "summary B", "description": "description B"},
        {"title": "C", "description": "description C"},
        {"title": "D", "summary": "<p>markup D</p>"},
        # Non-dict content entries are ignored in favor of the summary.
        {"title": "E", "summary": "summary E", "content": ["plain string"]},
        # Non-list content is ignored in favor of the summary.
        {"title": "F", "summary": "summary F", "content": "string content"},
    ]
    clusters = detect_important_clusters(entries, min_cluster_size=2)
    assert [item["summary"] for item in captured] == [
        "content A",
        "summary B",
        "description C",
        # Markup is stripped from the bounded body text.
        "markup D",
        "summary E",
        "summary F",
    ]
    assert len(clusters) == 1
    assert clusters[0]["mentions"] == 6
    # The compaction step must not mutate the caller's entries.
    assert entries[0]["summary"] == "summary A"


@pytest.mark.parametrize("missing_attr", ["_tfidf_vectorizer_cls", "_dbscan_cls"])
def test_detect_requires_scikit_learn(monkeypatch, missing_attr: str) -> None:
    """Clustering raises a clear error when scikit-learn is unavailable."""
    monkeypatch.setattr(rss_reader, missing_attr, None)
    with pytest.raises(RuntimeError, match="scikit-learn"):
        detect_important_clusters(
            [{"title": "T", "summary": "Some body text."}], min_cluster_size=2
        )


def test_calendar_empty_clusters_write_nothing(tmp_path: Path) -> None:
    """An empty cluster list is a no-op that does not create the directory."""
    out = tmp_path / "cal"
    write_calendar_html([], out)
    assert not out.exists()


def test_calendar_undated_clusters_without_window_write_nothing(
    tmp_path: Path,
) -> None:
    """Without window_days there is no range to derive, so nothing is written."""
    out = tmp_path / "cal"
    write_calendar_html([{"label": "x", "score": 1.0}], out, window_days=None)
    assert not out.exists()


def test_calendar_creates_missing_nested_output_directory(tmp_path: Path) -> None:
    """A missing nested output directory is created along with the calendar."""
    out = tmp_path / "missing" / "nested" / "calendar"
    clusters = [
        {
            "label": "rates",
            "rep_title": "Central bank raises interest rates",
            "score": 1.5,
            "mentions": 2,
            "sources": ["Feed A", "Feed B"],
            "start": dt.date(2026, 2, 18),
            "end": dt.date(2026, 2, 19),
        }
    ]
    write_calendar_html(clusters, out, window_days=None)
    assert out.is_dir()
    assert sorted(p.name for p in out.iterdir()) == [
        "calendar.html",
        "calendar_event_rates.html",
    ]
