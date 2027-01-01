"""Edge-case tests for framing.py (issue #122).

Deterministic, fully offline coverage of empty and very long text,
unicode and punctuation-heavy input, missing optional fields, and
boundary values for analyze_framing and _BoundedHeadlines. All dates
are fixed and every score comes from the real rule-based VADER
analyzer or a monkeypatched fake, so no test depends on the network,
the wall clock, or randomness.
"""

from __future__ import annotations

import pytest

import framing
from framing import MAX_RETAINED_HEADLINES_PER_SIDE, _BoundedHeadlines, analyze_framing

REF_DATE = "2026-06-15"
DAY = "2026-06-14"
LONG_TITLE_LEN = 20_000


def _add_story(
    conn,
    *,
    title: str,
    score: float = 10.0,
    sources: int = 4,
    status: str = "active",
    last_seen: str = DAY,
    slug: str | None = None,
):
    conn.execute(
        """INSERT INTO stories
           (slug, representative_title, first_seen, last_seen,
            peak_source_count, status, importance_score)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            slug or f"story-{title[:16] or 'untitled'}-{sources}",
            title,
            last_seen,
            last_seen,
            sources,
            status,
            score,
        ),
    )
    conn.commit()
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _add_headline(conn, story_id, source, title, *, url=None, published_at=None):
    if url is None:
        url = f"https://example.com/{story_id}/{abs(hash((source, title)))}"
    conn.execute(
        """INSERT INTO headlines
           (url, title, source, published_at, first_seen, last_seen, story_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (url, title, source, published_at, DAY, DAY, story_id),
    )
    conn.commit()


def _analyze(conn, **kwargs):
    kwargs.setdefault("reference_date", REF_DATE)
    return analyze_framing(conn, **kwargs)


def _polarized_story(conn, *, left_title, right_title, score=50.0, slug=None):
    """Create a story with one left and one right headline; return its id."""
    sid = _add_story(
        conn,
        title=left_title[:40] or right_title[:40] or "polarized",
        score=score,
        slug=slug,
    )
    _add_headline(conn, sid, "CNN Top Stories", left_title)
    _add_headline(conn, sid, "FOX News Latest", right_title)
    return sid


# ------------------------------------------------------------------
# Empty text and empty databases
# ------------------------------------------------------------------


def test_min_sources_zero_with_no_headlines_is_ignored(conn):
    """A story with zero headlines passes a 0-source filter but yields no result."""
    _add_story(conn, title="No Headlines At All")

    assert _analyze(conn, min_sources=0, min_divergence=0.0) == []


def test_story_with_only_center_headlines_has_no_divergence(conn):
    """Center-only coverage cannot produce a left/right comparison."""
    sid = _add_story(conn, title="Center Only Story")
    _add_headline(conn, sid, "AP News", "Wonderful amazing happy progress")
    _add_headline(conn, sid, "Reuters", "Terrible horrible awful disaster")

    assert _analyze(conn, min_sources=2, min_divergence=0.0) == []


def test_empty_titles_on_both_sides_never_diverge(conn):
    """Empty-string titles are skipped even on both sides at once."""
    sid = _add_story(conn, title="Empty Both Sides")
    _add_headline(conn, sid, "CNN Top Stories", "")
    _add_headline(conn, sid, "MSNBC Top Stories", "")
    _add_headline(conn, sid, "FOX News Latest", "")
    _add_headline(conn, sid, "Breitbart", "")

    assert _analyze(conn, min_sources=2, min_divergence=0.0) == []


# ------------------------------------------------------------------
# Very long text
# ------------------------------------------------------------------


def test_very_long_headline_titles_are_scored_and_retained_verbatim(conn):
    """Tens-of-thousands-of-characters headlines still score and are kept whole."""
    left_text = ("Amazing wonderful victory " * 1000)[:LONG_TITLE_LEN]
    right_text = ("Terrible horrible disaster " * 1000)[:LONG_TITLE_LEN]
    assert len(left_text) == LONG_TITLE_LEN
    assert len(right_text) == LONG_TITLE_LEN

    sid = _polarized_story(conn, left_title=left_text, right_title=right_text)

    results = _analyze(conn, min_sources=2, min_divergence=0.1)
    assert len(results) == 1
    d = results[0]
    assert d.story_id == sid
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    assert d.left_headlines[0][1] == left_text
    assert d.right_headlines[0][1] == right_text
    assert d.divergence > 0.1


def test_very_long_representative_title_is_preserved_in_results(conn):
    """A huge story title flows through to FramingDivergence unchanged."""
    long_title = "Progress " * 2_000  # 18_000 chars
    sid = _polarized_story(
        conn,
        left_title="Amazing wonderful victory celebrated today",
        right_title="Terrible horrible disaster strikes tonight",
    )
    conn.execute(
        "UPDATE stories SET representative_title = ? WHERE id = ?",
        (long_title, sid),
    )
    conn.commit()

    results = _analyze(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    assert results[0].title == long_title


def test_many_headlines_keep_full_counts_with_bounded_samples(conn):
    """Hundreds of headlines per side keep exact counts but bounded samples."""
    sid = _add_story(conn, title="Boundary Volume Story", score=90.0)
    left_sources = ["CNN Top Stories", "MSNBC Top Stories"]
    right_sources = ["FOX News Latest", "Breitbart"]
    for i in range(120):
        _add_headline(
            conn,
            sid,
            left_sources[i % 2],
            f"Wonderful amazing victory celebrates progress [{i}]",
            url=f"https://example.com/volume/left/{i}",
        )
    for i in range(100):
        _add_headline(
            conn,
            sid,
            right_sources[i % 2],
            f"Devastating horrible disaster causes suffering [{i}]",
            url=f"https://example.com/volume/right/{i}",
        )

    results = _analyze(conn, min_sources=2, min_divergence=0.1)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 120
    assert d.right_headline_count == 100
    assert len(d.left_headlines) <= MAX_RETAINED_HEADLINES_PER_SIDE
    assert len(d.right_headlines) <= MAX_RETAINED_HEADLINES_PER_SIDE


# ------------------------------------------------------------------
# Unicode and punctuation-heavy input
# ------------------------------------------------------------------


def test_unicode_emoji_titles_score_without_error_and_stay_in_range(conn):
    """Emoji-only headlines are handled by VADER without raising or leaking."""
    sid = _polarized_story(
        conn,
        left_title="🎉🚀✨🌈☀️🎊 celebration and joy for everyone!!!",
        right_title="😡😢💔🔥⚰️ catastrophe and despair for all!!!",
    )

    results = _analyze(conn, min_sources=2, min_divergence=0.0)

    assert len(results) == 1
    d = results[0]
    assert d.story_id == sid
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    for value in (d.left_sentiment, d.right_sentiment, d.center_sentiment):
        assert -1.0 <= value <= 1.0


def test_cjk_and_accented_titles_do_not_break_analysis(conn):
    """CJK and accented-script headlines are counted and stay within bounds."""
    sid = _polarized_story(
        conn,
        left_title="经济大幅增长，民众生活水平显著提高，令人欢欣鼓舞",
        right_title="经济严重衰退，民众生活陷入困境，局面令人痛心",
    )

    results = _analyze(conn, min_sources=2, min_divergence=0.0)

    assert len(results) == 1
    assert results[0].story_id == sid
    assert results[0].left_headline_count == 1
    assert results[0].right_headline_count == 1
    assert -1.0 <= results[0].left_sentiment <= 1.0
    assert -1.0 <= results[0].right_sentiment <= 1.0


def test_mixed_unicode_scripts_with_sentiment_words_still_diverge(conn):
    """Lexicon words surrounded by unicode decoration still drive divergence."""
    sid = _polarized_story(
        conn,
        left_title="«¡Amazing!» wonderful «victoire» — triumph 🎉",
        right_title="«¡Terrible!» horrible «défaite» — catastrophe 😱",
    )

    results = _analyze(conn, min_sources=2, min_divergence=0.1)

    assert len(results) == 1
    assert results[0].story_id == sid
    assert results[0].left_sentiment > results[0].right_sentiment
    assert results[0].divergence > 0.1


def test_punctuation_heavy_sentiment_titles_diverge(conn):
    """Repeated punctuation amplifies VADER scores but must not crash."""
    left_title = "!!!" * 200 + " Amazing wonderful victory " + "???" * 200
    right_title = "???" * 200 + " Terrible horrible disaster " + "!!!" * 200

    sid = _polarized_story(conn, left_title=left_title, right_title=right_title)

    results = _analyze(conn, min_sources=2, min_divergence=0.1)
    assert len(results) == 1
    assert results[0].story_id == sid
    assert results[0].divergence > 0.1


def test_very_long_punctuation_only_titles_are_neutral_and_excluded(conn):
    """A 5,000-character punctuation run scores neutral on both sides."""
    sid = _polarized_story(
        conn,
        left_title="!@#$%^&*()_+-=[]{}|;:'\",.<>/?~`" * 100,
        right_title="!@#$%^&*()_+-=[]{}|;:'\",.<>/?~`" * 100,
    )
    assert sid > 0

    # Neutral on both sides → zero divergence → excluded by any positive bar.
    assert _analyze(conn, min_sources=2, min_divergence=0.25) == []
    # Even at the inclusive zero boundary nothing is "divergent".
    results = _analyze(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    assert results[0].divergence == 0.0


# ------------------------------------------------------------------
# Missing optional fields
# ------------------------------------------------------------------


def test_empty_representative_title_falls_back_to_story(conn):
    """An empty-string representative title renders as 'Story'."""
    sid = _add_story(conn, title="", slug="empty-representative-title")
    _add_headline(conn, sid, "CNN Top Stories", "Amazing wonderful victory")
    _add_headline(conn, sid, "FOX News Latest", "Terrible horrible disaster")

    results = _analyze(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    assert results[0].title == "Story"


def test_story_missing_optional_metadata_still_analyzes(conn):
    """NULL peak_date/published_at and default summary do not affect framing."""
    sid = _add_story(conn, title="Sparse Metadata Story", score=0.0)
    conn.execute("UPDATE stories SET peak_date = NULL WHERE id = ?", (sid,))
    conn.commit()
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        "Amazing wonderful victory celebrated",
        published_at=None,
    )
    _add_headline(
        conn, sid, "FOX News Latest", "Terrible horrible disaster strikes", url=None
    )
    _add_headline(conn, sid, "AP News", "Policy update issued", published_at=None)

    results = _analyze(conn, min_sources=3, min_divergence=0.0)
    assert len(results) == 1
    assert results[0].story_id == sid
    assert results[0].importance_score == 0.0


def test_empty_source_strings_are_treated_as_center_not_sides(conn):
    """Headlines with an empty source name map to unknown lean (center)."""
    sid = _add_story(conn, title="Empty Source Names", sources=2)
    _add_headline(conn, sid, "", "Amazing wonderful victory")
    _add_headline(conn, sid, "", "Terrible horrible disaster")

    # min_sources=1 so the story reaches the analysis loop (both headlines
    # share one distinct source name), where both fall into center.
    assert _analyze(conn, min_sources=1, min_divergence=0.0) == []


def test_headlines_without_story_link_are_never_scored(conn):
    """Headlines whose story_id is NULL are invisible to framing analysis."""
    _add_headline(
        conn, None, "CNN Top Stories", "Amazing wonderful victory", url="u-orphan-l"
    )
    _add_headline(
        conn, None, "FOX News Latest", "Terrible horrible disaster", url="u-orphan-r"
    )

    assert _analyze(conn, min_sources=0, min_divergence=0.0) == []


# ------------------------------------------------------------------
# Boundary values
# ------------------------------------------------------------------


def test_lookback_window_boundary_is_inclusive_on_the_edge_date(conn):
    """last_seen exactly on reference_date - lookback_days is included."""
    boundary_date = "2026-06-01"  # REF_DATE - 14 days
    just_outside = "2026-05-31"

    for slug, last_seen in (("on-edge", boundary_date), ("off-edge", just_outside)):
        sid = _add_story(
            conn,
            title=f"Window {slug}",
            last_seen=last_seen,
            slug=slug,
        )
        _add_headline(
            conn, sid, "CNN Top Stories", "Amazing victory", url=f"u-{slug}-l"
        )
        _add_headline(
            conn, sid, "FOX News Latest", "Terrible disaster", url=f"u-{slug}-r"
        )

    results = _analyze(conn, min_sources=2, min_divergence=0.0, lookback_days=14)
    titles = {r.title for r in results}
    assert titles == {"Window on-edge"}


def test_zero_min_divergence_includes_every_both_sided_story_sorted(conn):
    """min_divergence=0.0 keeps all both-sided stories, sorted by divergence."""
    _polarized_story(
        conn,
        left_title="Amazing wonderful victory celebrated nationwide",
        right_title="Terrible horrible disaster strikes the coast",
        slug="strong-split",
    )
    _polarized_story(
        conn,
        left_title="Modest improvements announced this morning",
        right_title="Some concerns raised about the plan",
        slug="weak-split",
    )

    results = _analyze(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 2
    divergences = [r.divergence for r in results]
    assert divergences == sorted(divergences, reverse=True)
    assert all(d >= 0.0 for d in divergences)


def test_extreme_compound_scores_round_to_three_decimals(conn, monkeypatch):
    """Sentiment extremes of ±1.0 and rounding behave at the boundary."""
    sid = _add_story(conn, title="Rounding Boundary Story", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "left-max", url="u-round-l")
    _add_headline(conn, sid, "FOX News Latest", "right-min", url="u-round-r")
    _add_headline(conn, sid, "AP News", "center-ish", url="u-round-c")
    scores = {"left-max": 1.0, "right-min": -1.0, "center-ish": 0.3333333}
    monkeypatch.setattr(
        framing._analyzer,
        "polarity_scores",
        lambda title: {"compound": scores[title]},
    )

    results = _analyze(conn, min_sources=2, min_divergence=2.0)
    assert len(results) == 1
    d = results[0]
    assert d.story_id == sid
    assert d.left_sentiment == 1.0
    assert d.right_sentiment == -1.0
    assert d.center_sentiment == 0.333
    assert d.divergence == 2.0


def test_min_sources_boundary_matches_exact_source_count(conn):
    """source_count equal to min_sources passes; one fewer does not."""
    sid = _add_story(conn, title="Exact Sources Story", sources=3)
    _add_headline(conn, sid, "CNN Top Stories", "Amazing victory", url="u-src-l")
    _add_headline(conn, sid, "FOX News Latest", "Terrible disaster", url="u-src-r")
    _add_headline(conn, sid, "AP News", "Policy update", url="u-src-c")

    assert len(_analyze(conn, min_sources=3, min_divergence=0.0)) == 1
    assert _analyze(conn, min_sources=4, min_divergence=0.0) == []


# ------------------------------------------------------------------
# _BoundedHeadlines boundary behavior
# ------------------------------------------------------------------


def test_bounded_headlines_zero_limit_behaves_as_one():
    """limit=0 is clamped to 1: still counts everything, retains extremes."""
    sample = _BoundedHeadlines(limit=0)
    sample.add("Source", "a", 0.5)
    sample.add("Source", "b", -0.5)

    assert sample.count == 2
    assert sample.mean == 0.0
    headlines = sample.headlines()
    assert headlines == [("Source", "b", -0.5), ("Source", "a", 0.5)]


def test_bounded_headlines_limit_one_keeps_one_extreme_per_side():
    """With limit=1 each side keeps its single lowest and highest item."""
    sample = _BoundedHeadlines(limit=1)
    for idx, score in enumerate([0.25, -0.75, 0.5]):
        sample.add("Source", f"t{idx}", score)

    assert sample.count == 3
    assert abs(sample.mean - 0.0) < 1e-12
    # Lowest (-0.75) and highest (0.5) retained, sorted ascending.
    assert sample.headlines() == [
        ("Source", "t1", -0.75),
        ("Source", "t2", 0.5),
    ]


def test_bounded_headlines_single_add_returns_that_item():
    """One headline is both the low and high extreme, reported once."""
    sample = _BoundedHeadlines()
    sample.add("Source", "only", -0.42)

    assert sample.count == 1
    assert sample.mean == -0.42
    assert sample.headlines() == [("Source", "only", -0.42)]


def test_bounded_headlines_all_identical_scores_split_between_heaps():
    """Ties keep the earliest insertions on the low side, latest on high."""
    sample = _BoundedHeadlines(limit=4)
    for i in range(10):
        sample.add("Source", f"same-{i}", 0.1)

    assert sample.count == 10
    assert sample.mean == pytest.approx(0.1)
    headlines = sample.headlines()
    # Among identical scores the low heap keeps the earliest insertions
    # (ties on insertion order) while the high heap keeps the latest.
    assert len(headlines) == 4
    assert headlines == [
        ("Source", "same-0", 0.1),
        ("Source", "same-1", 0.1),
        ("Source", "same-8", 0.1),
        ("Source", "same-9", 0.1),
    ]
