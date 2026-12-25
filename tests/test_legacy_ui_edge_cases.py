"""Edge-case coverage for the legacy HTML calendar and review UI generators.

These tests pin :mod:`legacy_ui` behavior for empty data, missing optional
fields, special characters that require escaping, and boundary values (date
windows, score scaling, and numeric coercion). They are offline and
deterministic; the only time-dependent path is frozen with monkeypatch.
"""

import datetime as dt
import json
from pathlib import Path

import pytest

import legacy_ui


class _FrozenDatetime(dt.datetime):
    """Datetime whose ``now()`` is pinned to a Sunday for window tests."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 3, 15, 12, 0, 0, tzinfo=tz or dt.timezone.utc)


def test_calendar_missing_optional_fields_use_defaults(tmp_path: Path) -> None:
    """A cluster with only label/score/dates still renders with safe defaults."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Min",
                "score": 2.5,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            }
        ],
        out,
        window_days=None,
    )

    assert sorted(p.name for p in out.iterdir()) == [
        "calendar.html",
        "calendar_event_min.html",
    ]

    event = (out / "calendar_event_min.html").read_text(encoding="utf-8")
    # rep_title, mentions, sources, and items are all optional.
    assert "<title>Story</title>" in event
    assert "<h1>Story</h1>" in event
    assert "Score: 2.50 — Mentions: 0" in event
    assert "<ul>\n</ul>" in event

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "data-sources=''" in calendar
    assert "data-multi='0'" in calendar
    assert "data-score='2.500'" in calendar
    assert "title=''" in calendar
    assert "href='calendar_event_min.html'" in calendar


def test_calendar_empty_rep_title_and_item_fields_fall_back(
    tmp_path: Path,
) -> None:
    """Empty strings are falsy, so they hit the same fallbacks as missing ones."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Empty",
                "rep_title": "",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
                "items": [
                    {
                        "title": "T",
                        "link": "https://example.com/x",
                        "feed": "",
                        "date": "",
                    },
                ],
            }
        ],
        out,
        window_days=None,
    )

    event = (out / "calendar_event_empty.html").read_text(encoding="utf-8")
    assert "<title>Story</title>" in event
    assert '<li><a href="https://example.com/x">T</a> —  — </li>' in event

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # The anchor label falls back to "Story" for an empty rep_title.
    assert "data-label='Empty'" in calendar
    assert ">Story</a>" in calendar


def test_calendar_label_slugs_and_attribute_escaping(tmp_path: Path) -> None:
    """Labels drive event file names via slugify and are escaped in attributes."""
    out = tmp_path / "cal"
    clusters = [
        {
            "label": None,
            "score": 1.0,
            "start": dt.date(2026, 2, 18),
            "end": dt.date(2026, 2, 18),
        },
        {
            "label": "!!!",
            "score": 1.0,
            "start": dt.date(2026, 2, 18),
            "end": dt.date(2026, 2, 18),
        },
        {
            "label": "O'Brien & <Sons>",
            "score": 1.0,
            "start": dt.date(2026, 2, 18),
            "end": dt.date(2026, 2, 18),
        },
    ]

    legacy_ui.write_calendar_html(clusters, out, window_days=None)

    assert sorted(p.name for p in out.iterdir()) == [
        "calendar.html",
        "calendar_event_item.html",
        "calendar_event_none.html",
        "calendar_event_o-brien-sons.html",
    ]
    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # A missing label slugifies from str(None) == "None"; a punctuation-only
    # label falls back to slugify's "item" placeholder.
    assert "data-label='None'" in calendar
    assert "data-label='!!!'" in calendar
    # html.escape keeps the single-quoted data attribute safe.
    assert "data-label='O&#x27;Brien &amp; &lt;Sons&gt;'" in calendar
    assert "href='calendar_event_none.html'" in calendar
    assert "href='calendar_event_item.html'" in calendar
    assert "href='calendar_event_o-brien-sons.html'" in calendar


def test_calendar_skips_inverted_date_ranges(tmp_path: Path) -> None:
    """Clusters whose start is after their end are dropped entirely."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Inverted",
                "score": 5.0,
                "start": dt.date(2026, 2, 20),
                "end": dt.date(2026, 2, 18),
            },
            {
                "label": "Valid",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            },
        ],
        out,
        window_days=None,
    )

    assert not (out / "calendar_event_inverted.html").exists()
    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "data-label='Inverted'" not in calendar
    assert "href='calendar_event_valid.html'" in calendar


def test_calendar_all_clusters_skipped_still_writes_grid(tmp_path: Path) -> None:
    """Even when every cluster is dropped, the calendar page is written."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Inverted",
                "score": 5.0,
                "start": dt.date(2026, 2, 20),
                "end": dt.date(2026, 2, 18),
            }
        ],
        out,
        window_days=None,
    )

    assert sorted(p.name for p in out.iterdir()) == ["calendar.html"]
    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # The 3-day span still renders day cells for the empty week.
    assert "<td>2026-02-18</td>" in calendar
    assert "calendar_event_" not in calendar


def test_calendar_single_day_and_one_sided_dates(tmp_path: Path) -> None:
    """start==end renders one column; a missing bound falls back to the other."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Single",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            },
            {"label": "StartOnly", "score": 1.0, "start": dt.date(2026, 2, 19)},
            {"label": "EndOnly", "score": 1.0, "end": dt.date(2026, 2, 21)},
        ],
        out,
        window_days=None,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # All three are single-day events even though two omit one boundary.
    assert calendar.count("colspan='1'") == 3
    assert "colspan='2'" not in calendar
    for slug in ("single", "startonly", "endonly"):
        assert f"href='calendar_event_{slug}.html'" in calendar
        assert (out / f"calendar_event_{slug}.html").exists()


def test_calendar_zero_window_writes_header_only_grid(tmp_path: Path) -> None:
    """window_days=0 collapses to no week rows but still writes the page."""
    out = tmp_path / "cal"

    legacy_ui.write_calendar_html(
        [
            {
                "label": "Any",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            }
        ],
        out,
        window_days=0,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "<table class='calendar'>" in calendar
    assert "<td class='week-label'>" not in calendar
    assert "calendar_event_" not in calendar


def test_calendar_clips_events_to_window_and_caps_favicons(
    tmp_path: Path, monkeypatch
) -> None:
    """Events are clipped to the display window; multi-week spans split per week."""
    monkeypatch.setattr(legacy_ui.dt, "datetime", _FrozenDatetime)

    out = tmp_path / "cal"
    legacy_ui.write_calendar_html(
        [
            # Spans both weeks of the window and beyond on both sides.
            {
                "label": "Wide",
                "score": 4.0,
                "sources": ["A", "B", "C"],
                "start": dt.date(2026, 2, 25),
                "end": dt.date(2026, 3, 17),
            },
            # Entirely before the window: skipped without an event page.
            {
                "label": "Early",
                "score": 1.0,
                "start": dt.date(2026, 2, 1),
                "end": dt.date(2026, 2, 2),
            },
            # Starts before the window and ends inside it: clipped to 4 days.
            {
                "label": "Partial",
                "score": 0.0,
                "start": dt.date(2026, 1, 1),
                "end": dt.date(2026, 3, 5),
            },
        ],
        out,
        window_days=14,
    )

    # 2026-03-15 is a Sunday, so the 14-day window is two full Mon..Sun weeks.
    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert "2026-03-02" in calendar  # first week label
    assert "2026-03-09" in calendar  # second week label
    # "Wide" covers all 7 columns of each week; "Partial" covers 4 clipped days.
    assert calendar.count("colspan='7'") == 2
    assert calendar.count("colspan='4'") == 1
    # One "Wide" segment per week, each capped at the first two source favicons;
    # all three sources stay in the data attribute.
    wide_lines = [line for line in calendar.splitlines() if "data-label='Wide'" in line]
    assert len(wide_lines) == 2
    assert all(line.count("<img") == 2 for line in wide_lines)
    assert "data-sources='A|B|C'" in calendar
    assert "data-multi='1'" in calendar

    assert (out / "calendar_event_wide.html").exists()
    assert (out / "calendar_event_partial.html").exists()
    assert not (out / "calendar_event_early.html").exists()


def test_calendar_undated_clusters_default_to_today(
    tmp_path: Path, monkeypatch
) -> None:
    """Without start/end, clusters are placed on the current UTC day."""
    # Frozen "today" is Sunday 2026-03-15; the 7-day window ends that day.
    monkeypatch.setattr(legacy_ui.dt, "datetime", _FrozenDatetime)

    out = tmp_path / "cal"
    legacy_ui.write_calendar_html(
        [
            {"label": "Undated", "score": 1.0},
            {
                "label": "Dated",
                "score": 2.0,
                "start": dt.date(2026, 3, 10),
                "end": dt.date(2026, 3, 10),
            },
        ],
        out,
        window_days=7,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    assert (out / "calendar_event_undated.html").exists()
    assert "href='calendar_event_undated.html'" in calendar
    assert "href='calendar_event_dated.html'" in calendar
    # Both events occupy a single day within the window.
    assert calendar.count("colspan='1'") == 2


def test_calendar_score_scaling_bounds(tmp_path: Path) -> None:
    """Score normalization clamps font scaling and maps weight onto hue."""
    out = tmp_path / "cal"
    legacy_ui.write_calendar_html(
        [
            {
                "label": "Top",
                "score": 4.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            },
            {
                "label": "Mid",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            },
            {
                "label": "Zero",
                "score": 0.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            },
        ],
        out,
        window_days=None,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    # data-score keeps three decimals for client-side sorting.
    assert "data-score='4.000'" in calendar
    assert "data-score='1.000'" in calendar
    assert "data-score='0.000'" in calendar
    # Highest score has weight 1.0: hue 0 and font size capped at 1.2em.
    assert "background:hsl(0,85%,45%);font-size:1.20em;" in calendar
    # Weight 0.25: hue (1 - 0.25) * 240 = 180; font 0.95 + 0.25 * 0.6 = 1.10em.
    assert "background:hsl(180,85%,45%);font-size:1.10em;" in calendar
    # Weight 0.0: hue 240 and the 0.95em floor.
    assert "background:hsl(240,85%,45%);font-size:0.95em;" in calendar


def test_calendar_requires_score_field(tmp_path: Path) -> None:
    """score is required: clusters without it raise KeyError before any writes."""
    out = tmp_path / "cal"

    with pytest.raises(KeyError, match="score"):
        legacy_ui.write_calendar_html([{"label": "NoScore"}], out, window_days=7)

    # The failure happens before the output directory is created.
    assert not out.exists()


def test_calendar_item_field_fallbacks(tmp_path: Path) -> None:
    """Items with missing or unsafe fields fall back to "#" and link text."""
    out = tmp_path / "cal"
    legacy_ui.write_calendar_html(
        [
            {
                "label": "Items",
                "score": 1.0,
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
                "items": [
                    {},
                    {"title": "", "link": "https://example.com/ok"},
                    {"title": None, "link": "javascript:bad()"},
                    {
                        "link": "https://example.com/only-link",
                        "feed": "F",
                        "date": "2026-02-18",
                    },
                ],
            }
        ],
        out,
        window_days=None,
    )

    event = (out / "calendar_event_items.html").read_text(encoding="utf-8")
    lines = [line for line in event.splitlines() if line.startswith("<li>")]
    assert lines == [
        '<li><a href="#">#</a> —  — </li>',
        '<li><a href="https://example.com/ok">https://example.com/ok</a> —  — </li>',
        '<li><a href="#">#</a> —  — </li>',
        '<li><a href="https://example.com/only-link">https://example.com/only-link</a>'
        " — F — 2026-02-18</li>",
    ]


def test_calendar_embedded_clusters_json_is_script_safe(tmp_path: Path) -> None:
    """The embedded CLUSTERS payload escapes &, <, and > for the inline script."""
    out = tmp_path / "cal"
    legacy_ui.write_calendar_html(
        [
            {
                "label": "Json & <Co>",
                "rep_title": "A & B <C>",
                "score": 1.0,
                "sources": ["S & T"],
                "start": dt.date(2026, 2, 18),
                "end": dt.date(2026, 2, 18),
            }
        ],
        out,
        window_days=None,
    )

    calendar = (out / "calendar.html").read_text(encoding="utf-8")
    payload_line = next(
        line
        for line in calendar.splitlines()
        if line.startswith("<script>window.CLUSTERS = ")
    )
    prefix = "<script>window.CLUSTERS = "
    payload = payload_line[len(prefix) : -len(";</script>")]
    # Raw markup characters cannot appear inside the inline script payload.
    assert "<" not in payload
    assert ">" not in payload
    assert "&" not in payload
    assert "\\u0026" in payload


def test_review_ui_missing_fields_use_defaults(tmp_path: Path) -> None:
    """Optional fields get defaults; missing dates stringify as "None"."""
    out = tmp_path / "review"

    legacy_ui.write_review_ui([{"label": "Bare"}], out)

    review_data = json.loads((out / "review.json").read_text(encoding="utf-8"))
    assert review_data == [
        {
            "label": "Bare",
            "rep_title": None,
            "score": 0.0,
            "mentions": 0,
            "sources": [],
            # str(None) == "None" keeps the JSON field shape stable.
            "start": "None",
            "end": "None",
            "items": [],
        }
    ]


def test_review_ui_numeric_coercion_and_unicode(tmp_path: Path) -> None:
    """Scores coerce to float, mentions truncate to int, unicode survives."""
    out = tmp_path / "review"
    legacy_ui.write_review_ui(
        [
            {
                "label": "Coerce",
                "rep_title": "Ünî & <b>T</b>",
                "score": 3,
                "mentions": 2.7,
            },
            {
                "label": "Negative",
                "score": -1.5,
                "mentions": -5,
            },
        ],
        out,
    )

    review_data = json.loads((out / "review.json").read_text(encoding="utf-8"))
    assert review_data[0]["score"] == 3.0
    assert isinstance(review_data[0]["score"], float)
    assert review_data[0]["mentions"] == 2  # int() truncates toward zero
    assert review_data[0]["rep_title"] == "Ünî & <b>T</b>"
    assert review_data[1]["score"] == -1.5
    assert review_data[1]["mentions"] == -5


def test_review_ui_item_sanitization_and_passthrough(tmp_path: Path) -> None:
    """Dict items get sanitized links; non-dict items pass through untouched."""
    out = tmp_path / "review"
    legacy_ui.write_review_ui(
        [
            {
                "label": "Items",
                "score": 1.0,
                "items": [
                    "plain-string-item",
                    {"title": "NoLink"},
                    {"title": "Bad", "link": "javascript:alert(1)"},
                    {
                        "link": "https://example.com/a?b=1&c=2",
                        "feed": "F",
                        "date": "2026-02-18",
                    },
                    {"title": "EmptyLink", "link": ""},
                ],
            },
            {"label": "NoItems", "score": 1.0, "items": []},
        ],
        out,
    )

    review_data = json.loads((out / "review.json").read_text(encoding="utf-8"))
    items = review_data[0]["items"]
    # Non-mapping items are preserved verbatim.
    assert items[0] == "plain-string-item"
    # A missing link becomes "#", while the rest of the item is kept.
    assert items[1] == {"title": "NoLink", "link": "#"}
    assert items[2] == {"title": "Bad", "link": "#"}
    # Safe http(s) links and extra fields survive.
    assert items[3] == {
        "link": "https://example.com/a?b=1&c=2",
        "feed": "F",
        "date": "2026-02-18",
    }
    assert items[4] == {"title": "EmptyLink", "link": "#"}
    assert review_data[1]["items"] == []
