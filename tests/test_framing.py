"""Tests for framing.py — sentiment divergence detection."""

from datetime import datetime, timedelta

import db
import framing
from framing import (
    MAX_RETAINED_HEADLINES_PER_SIDE,
    FramingDivergence,
    _BoundedHeadlines,
    analyze_framing,
)


def _add_story(conn, title="Test Story", score=10.0, sources=4, status="active"):
    today = datetime.now().strftime("%Y-%m-%d")
    conn.execute(
        """INSERT INTO stories
           (slug, representative_title, first_seen, last_seen,
            peak_source_count, status, importance_score)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (f"test-{title[:20]}", title, today, today, sources, status, score),
    )
    conn.commit()
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _add_headline(conn, story_id, source, title, url=None):
    today = datetime.now().strftime("%Y-%m-%d")
    if url is None:
        url = f"https://example.com/{hash((source, title))}"
    conn.execute(
        """INSERT INTO headlines (url, title, source, first_seen, last_seen, story_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (url, title, source, today, today, story_id),
    )
    conn.commit()


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------


def test_no_stories(conn):
    """Empty DB → no divergences."""
    assert analyze_framing(conn) == []


def test_story_only_one_side(conn):
    """Story with only left sources — no divergence possible."""
    sid = _add_story(conn, "Left Only", sources=3)
    _add_headline(conn, sid, "CNN Top Stories", "Great news for everyone today")
    _add_headline(conn, sid, "MSNBC Top Stories", "Wonderful progress reported")
    _add_headline(conn, sid, "NPR News", "Positive developments emerge")
    assert analyze_framing(conn, min_divergence=0.0) == []


def test_same_tone_no_divergence(conn):
    """Both sides neutral — divergence below threshold."""
    sid = _add_story(conn, "Bipartisan Story", sources=4)
    _add_headline(conn, sid, "CNN Top Stories", "Congress meets on Tuesday")
    _add_headline(conn, sid, "MSNBC Top Stories", "Congress session scheduled")
    _add_headline(conn, sid, "FOX News Latest", "Congress convenes Tuesday")
    _add_headline(conn, sid, "Breitbart", "Congressional session set for Tuesday")
    # Neutral headlines → very low divergence
    results = analyze_framing(conn, min_divergence=0.5)
    assert len(results) == 0


def test_divergence_detected(conn):
    """Opposite framing should produce a divergence."""
    sid = _add_story(conn, "Polarized Issue", sources=4, score=50.0)
    # Positive left framing
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        "Historic victory celebrates amazing progress and joy",
    )
    _add_headline(
        conn,
        sid,
        "MSNBC Top Stories",
        "Wonderful triumph brings hope and happiness to millions",
    )
    # Negative right framing
    _add_headline(
        conn,
        sid,
        "FOX News Latest",
        "Devastating disaster causes horrible suffering and pain",
    )
    _add_headline(
        conn, sid, "Breitbart", "Terrible catastrophe brings destruction and misery"
    )

    results = analyze_framing(conn, min_divergence=0.1)
    assert len(results) >= 1
    d = results[0]
    assert d.story_id == sid
    assert d.divergence > 0.1
    assert d.left_sentiment > d.right_sentiment
    assert len(d.left_headlines) == 2
    assert len(d.right_headlines) == 2


def test_min_sources_filter(conn):
    """Stories below min_sources should be excluded."""
    sid = _add_story(conn, "Small Story", sources=2, score=5.0)
    _add_headline(conn, sid, "CNN Top Stories", "Great wonderful amazing news")
    _add_headline(conn, sid, "FOX News Latest", "Terrible horrible disaster strikes")
    # min_sources=3 → excluded
    assert analyze_framing(conn, min_sources=3, min_divergence=0.0) == []
    # min_sources=2 → included
    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) >= 1


def test_artifact_sources_excluded_from_framing_analysis(conn):
    """Legacy digest pseudo-sources must not affect sentiment or samples."""
    sid = _add_story(conn, "Artifact Framing", sources=2, score=10.0)
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        "Wonderful victory celebrates progress",
        url="https://example.com/artifact-framing/left",
    )
    _add_headline(
        conn,
        sid,
        "FOX News Latest",
        "Terrible disaster causes suffering",
        url="https://example.com/artifact-framing/right",
    )
    _add_headline(
        conn,
        sid,
        f"{db.ARTIFACT_SOURCE_PREFIX} - 2026-12-18",
        "Amazing wonderful joy and happiness",
        url="https://example.com/artifact-framing/artifact",
    )

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    divergence = results[0]
    assert divergence.center_sentiment == 0.0
    assert divergence.left_headline_count == 1
    assert divergence.right_headline_count == 1
    sample_titles = [
        title for _, title, _ in divergence.left_headlines + divergence.right_headlines
    ]
    assert "Amazing wonderful joy and happiness" not in sample_titles


def test_min_sources_ignores_artifact_pseudo_sources(conn):
    """The framing source-count gate must not count digest pseudo-sources."""
    sid = _add_story(conn, "Artifact Threshold", sources=2, score=10.0)
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        "Wonderful victory celebrates progress",
        url="https://example.com/artifact-threshold/left",
    )
    _add_headline(
        conn,
        sid,
        "FOX News Latest",
        "Terrible disaster causes suffering",
        url="https://example.com/artifact-threshold/right",
    )
    _add_headline(
        conn,
        sid,
        f"{db.ARTIFACT_SOURCE_PREFIX} - 2026-12-18",
        "Legacy digest artifact headline",
        url="https://example.com/artifact-threshold/artifact",
    )

    assert analyze_framing(conn, min_sources=3, min_divergence=0.0) == []
    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1


def test_dataclass_fields(conn):
    """FramingDivergence has expected fields."""
    d = FramingDivergence(
        story_id=1,
        title="Test",
        importance_score=10.0,
        left_sentiment=0.5,
        right_sentiment=-0.3,
        center_sentiment=0.1,
        divergence=0.8,
    )
    assert d.divergence == 0.8
    assert d.left_headlines == []
    assert d.right_headlines == []


def test_sorted_by_divergence(conn):
    """Results should be sorted by divergence descending."""
    # Story 1: mild divergence
    sid1 = _add_story(conn, "Mild Story", sources=4, score=20.0)
    _add_headline(
        conn, sid1, "CNN Top Stories", "Good news reported today in Washington"
    )
    _add_headline(conn, sid1, "MSNBC Top Stories", "Nice progress on legislation")
    _add_headline(
        conn, sid1, "FOX News Latest", "Concerns raised about policy direction"
    )
    _add_headline(
        conn, sid1, "Breitbart", "Questionable moves from government officials"
    )

    # Story 2: extreme divergence
    sid2 = _add_story(conn, "Extreme Story", sources=4, score=30.0)
    _add_headline(
        conn,
        sid2,
        "CNN Top Stories",
        "Magnificent spectacular glorious triumph for all",
    )
    _add_headline(
        conn,
        sid2,
        "MSNBC Top Stories",
        "Beautiful wonderful celebration of amazing victory",
    )
    _add_headline(
        conn,
        sid2,
        "FOX News Latest",
        "Catastrophic devastating horrible failure destroys everything",
    )
    _add_headline(
        conn, sid2, "Breitbart", "Disastrous terrible appalling collapse and total ruin"
    )

    results = analyze_framing(conn, min_divergence=0.0)
    if len(results) >= 2:
        assert results[0].divergence >= results[1].divergence


def test_reference_date(conn):
    """reference_date parameter filters old stories."""
    old_date = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
    conn.execute(
        """INSERT INTO stories
           (slug, representative_title, first_seen, last_seen,
            peak_source_count, status, importance_score)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ("old-story", "Old Story", old_date, old_date, 4, "gone", 20.0),
    )
    conn.commit()
    sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    _add_headline(conn, sid, "CNN Top Stories", "Wonderful amazing happy great news")
    _add_headline(conn, sid, "FOX News Latest", "Terrible horrible awful disaster")

    # With short lookback → not found
    results = analyze_framing(
        conn,
        min_sources=2,
        min_divergence=0.0,
        lookback_days=7,
        reference_date=datetime.now().strftime("%Y-%m-%d"),
    )
    assert len(results) == 0

    # With long lookback → found
    results = analyze_framing(
        conn,
        min_sources=2,
        min_divergence=0.0,
        lookback_days=90,
        reference_date=datetime.now().strftime("%Y-%m-%d"),
    )
    assert len(results) >= 1


def test_center_sentiment_calculated(conn):
    """Center sentiment should be populated when center sources exist."""
    sid = _add_story(conn, "Center Test", sources=5, score=25.0)
    _add_headline(conn, sid, "CNN Top Stories", "Wonderful victory for progress")
    _add_headline(conn, sid, "FOX News Latest", "Terrible defeat for the nation")
    _add_headline(conn, sid, "AP News", "Policy announced at press conference")

    results = analyze_framing(conn, min_sources=3, min_divergence=0.0)
    if results:
        # center_sentiment should be a float (AP is center)
        assert isinstance(results[0].center_sentiment, float)


def test_bounds_retained_headlines_but_keeps_counts(conn):
    """Large stories keep bounded samples while reporting full side counts."""
    sid = _add_story(conn, "Huge Story", sources=4, score=80.0)
    left_count = 40
    right_count = 30
    left_sources = ["CNN Top Stories", "MSNBC Top Stories"]
    right_sources = ["FOX News Latest", "Breitbart"]
    for i in range(left_count):
        _add_headline(
            conn,
            sid,
            left_sources[i % len(left_sources)],
            f"Wonderful victory celebrates amazing progress [{i}]",
        )
    for i in range(right_count):
        _add_headline(
            conn,
            sid,
            right_sources[i % len(right_sources)],
            f"Devastating disaster horrible suffering [{i}]",
        )

    results = analyze_framing(conn, min_divergence=0.1)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == left_count
    assert d.right_headline_count == right_count
    assert len(d.left_headlines) <= MAX_RETAINED_HEADLINES_PER_SIDE
    assert len(d.right_headlines) <= MAX_RETAINED_HEADLINES_PER_SIDE
    assert [score for _, _, score in d.left_headlines] == sorted(
        score for _, _, score in d.left_headlines
    )


def test_bounded_headlines_preserve_low_high_extremes_and_ties():
    sample = _BoundedHeadlines(limit=6)
    for idx, score in enumerate([0.0, 0.0, 0.5, -0.5, 0.0, 0.25, -0.75, 0.0]):
        sample.add("Source", f"title-{idx}", score)

    assert sample.count == 8
    expected_mean = sum([0.0, 0.0, 0.5, -0.5, 0.0, 0.25, -0.75, 0.0]) / 8
    assert abs(sample.mean - expected_mean) < 1e-12
    # Lowest 3 by (score, insertion order) and highest 3, sorted ascending.
    assert sample.headlines() == [
        ("Source", "title-6", -0.75),
        ("Source", "title-3", -0.5),
        ("Source", "title-0", 0.0),
        ("Source", "title-7", 0.0),
        ("Source", "title-5", 0.25),
        ("Source", "title-2", 0.5),
    ]


def test_bounded_headlines_empty():
    sample = _BoundedHeadlines()

    assert sample.count == 0
    assert sample.mean == 0.0
    assert sample.headlines() == []


def test_empty_headline_titles_do_not_produce_divergence(conn):
    """Rows with empty titles are ignored even when both sides have coverage."""
    sid = _add_story(conn, "Empty Headlines", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "")
    _add_headline(conn, sid, "FOX News Latest", "")

    assert analyze_framing(conn, min_sources=2, min_divergence=0.0) == []


def test_duplicate_headlines_are_counted_independently(conn):
    sid = _add_story(conn, "Duplicate Headlines", sources=2)
    duplicate_title = "Wonderful victory brings amazing progress"
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        duplicate_title,
        url="https://example.com/duplicate/left-1",
    )
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        duplicate_title,
        url="https://example.com/duplicate/left-2",
    )
    _add_headline(
        conn,
        sid,
        "FOX News Latest",
        "Terrible disaster causes horrible suffering",
        url="https://example.com/duplicate/right",
    )

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)

    assert len(results) == 1
    assert results[0].left_headline_count == 2
    assert results[0].right_headline_count == 1
    assert [title for _, title, _ in results[0].left_headlines] == [
        duplicate_title,
        duplicate_title,
    ]


def test_orphaned_headlines_without_story_rows_are_ignored(conn):
    """Headlines whose story row is missing cannot create a framing result."""
    _add_headline(conn, 9999, "CNN Top Stories", "Wonderful victory")
    _add_headline(conn, 9999, "FOX News Latest", "Terrible disaster")

    assert analyze_framing(conn, min_sources=2, min_divergence=0.0) == []


def test_divergence_threshold_is_inclusive(conn, monkeypatch):
    sid = _add_story(conn, "Threshold Story", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "left")
    _add_headline(conn, sid, "FOX News Latest", "right")
    scores = {"left": 0.5, "right": -0.25}
    monkeypatch.setattr(
        framing._analyzer,
        "polarity_scores",
        lambda title: {"compound": scores[title]},
    )

    at_threshold = analyze_framing(conn, min_sources=2, min_divergence=0.75)
    above_threshold = analyze_framing(conn, min_sources=2, min_divergence=0.751)

    assert len(at_threshold) == 1
    assert at_threshold[0].divergence == 0.75
    assert above_threshold == []


# ------------------------------------------------------------------
# Edge cases: empty/whitespace text, unknown leans, ties, punctuation
# ------------------------------------------------------------------


def test_whitespace_only_titles_are_counted_as_neutral_headlines(conn, monkeypatch):
    """Whitespace-only titles pass the empty-title guard and score as neutral."""
    sid = _add_story(conn, "Whitespace Titles", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "left text")
    _add_headline(
        conn,
        sid,
        "CNN Top Stories",
        "   ",
        url="https://example.com/whitespace/left-2",
    )
    _add_headline(conn, sid, "FOX News Latest", "right text")
    scores = {"left text": 0.6, "   ": 0.0, "right text": -0.6}
    monkeypatch.setattr(
        framing._analyzer,
        "polarity_scores",
        lambda title: {"compound": scores[title]},
    )

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    # The whitespace headline is counted and dilutes the left average toward 0.
    assert d.left_headline_count == 2
    assert d.right_headline_count == 1
    assert d.left_sentiment == 0.3
    assert d.right_sentiment == -0.6
    assert d.divergence == 0.9


def test_empty_titles_skipped_while_whitespace_titles_counted(conn):
    """Empty titles are dropped; a whitespace-only title still counts for a side."""
    sid = _add_story(conn, "Empty vs Whitespace", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "")
    _add_headline(conn, sid, "FOX News Latest", "   ")

    # The left side holds only an empty title (dropped), so no comparison
    # is possible even at a zero divergence threshold.
    assert analyze_framing(conn, min_sources=2, min_divergence=0.0) == []


def test_unknown_lean_sources_are_treated_as_center_not_sides(conn):
    """Sources without a lean mapping count as center, never left or right."""
    sid = _add_story(conn, "Unknown Lean", sources=4)
    _add_headline(conn, sid, "CNN Top Stories", "Wonderful victory celebrates progress")
    _add_headline(conn, sid, "FOX News Latest", "Terrible disaster causes suffering")
    _add_headline(
        conn,
        sid,
        "Mystery Gazette",
        "Amazing joy and happiness everywhere",
        url="https://example.com/unknown-lean/gazette",
    )
    _add_headline(
        conn,
        sid,
        "",
        "Amazing joy and happiness everywhere",
        url="https://example.com/unknown-lean/empty-source",
    )

    results = analyze_framing(conn, min_sources=4, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    sample_sources = [src for src, _, _ in d.left_headlines + d.right_headlines]
    assert "Mystery Gazette" not in sample_sources
    assert "" not in sample_sources
    # Both unknown-lean headlines are pooled into the center bucket.
    assert d.center_sentiment > 0.5


def test_story_with_only_unknown_lean_sources_has_no_divergence(conn):
    """Without left and right coverage, unknown-lean sources cannot diverge."""
    sid = _add_story(conn, "All Unknown", sources=3)
    _add_headline(conn, sid, "Mystery Gazette", "Wonderful victory")
    _add_headline(conn, sid, "Puzzle Journal", "Terrible disaster")
    _add_headline(
        conn,
        sid,
        "",
        "Amazing progress",
        url="https://example.com/unknown-only/empty-source",
    )

    assert analyze_framing(conn, min_sources=3, min_divergence=0.0) == []


def test_tied_counts_and_identical_sentiment_give_zero_divergence(conn, monkeypatch):
    """Equal side counts and identical sentiment yield zero divergence."""
    sid = _add_story(conn, "Tied Story", sources=4)
    _add_headline(conn, sid, "CNN Top Stories", "left one")
    _add_headline(conn, sid, "MSNBC Top Stories", "left two")
    _add_headline(conn, sid, "FOX News Latest", "right one")
    _add_headline(conn, sid, "Breitbart", "right two")
    scores = {
        "left one": 0.2,
        "left two": 0.2,
        "right one": 0.2,
        "right two": 0.2,
    }
    monkeypatch.setattr(
        framing._analyzer,
        "polarity_scores",
        lambda title: {"compound": scores[title]},
    )

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == d.right_headline_count == 2
    assert d.left_sentiment == d.right_sentiment == 0.2
    assert d.divergence == 0.0
    # Zero divergence passes the 0.0 threshold but not any positive one.
    assert analyze_framing(conn, min_sources=2, min_divergence=0.001) == []


def test_punctuation_wrapped_keywords_still_drive_sentiment(conn):
    """Sentiment words wrapped in punctuation are still scored by VADER."""
    sid = _add_story(conn, "Punctuation Framing", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "!!!Amazing!!!")
    _add_headline(conn, sid, "FOX News Latest", "Terrible disaster causes suffering")

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    # Exclamation marks amplify the positive keyword (compound ≈ 0.72).
    assert d.left_sentiment > 0.7
    assert d.right_sentiment < -0.5
    assert d.left_sentiment > d.right_sentiment
    assert d.divergence > 1.0


def test_punctuation_only_titles_score_neutral_but_are_counted(conn):
    """A title made only of punctuation scores exactly neutral."""
    sid = _add_story(conn, "Punctuation Only", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "!!! ??? ...")
    _add_headline(conn, sid, "FOX News Latest", "Wonderful victory celebrates progress")

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 1
    assert d.left_sentiment == 0.0
    assert d.right_sentiment > 0.5
    assert d.divergence > 0.5


# ------------------------------------------------------------------
# Edge cases: mixed case, repeated keyword matches, neutral/no-match
# ------------------------------------------------------------------


def test_mixed_case_keywords_score_like_lowercase():
    """VADER case-folds tokens, so mixed-case keywords match lowercase."""
    analyzer = framing._analyzer
    assert analyzer.polarity_scores("GrEaT victory") == analyzer.polarity_scores(
        "great victory"
    )
    assert analyzer.polarity_scores("tErRIBLE disaster") == analyzer.polarity_scores(
        "terrible disaster"
    )
    # Case folding also holds when punctuation is mixed in.
    assert analyzer.polarity_scores("GrEaT!!!") == analyzer.polarity_scores("great!!!")


def test_mixed_case_headlines_drive_sentiment_divergence(conn):
    """Mixed-case sentiment words are scored, producing divergence."""
    sid = _add_story(conn, "Mixed Case Framing", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "GrEaT victory")
    _add_headline(conn, sid, "FOX News Latest", "tErRIBLE disaster")

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    assert d.left_sentiment > 0.6
    assert d.right_sentiment < -0.7
    assert d.divergence > 1.4


def test_all_caps_amplification_only_when_some_words_capped():
    """VADER boosts an ALL-CAPS keyword only when others are not capped."""
    analyzer = framing._analyzer
    plain = analyzer.polarity_scores("amazing victory")["compound"]
    capped = analyzer.polarity_scores("AMAZING victory")["compound"]
    # A single ALL-CAPS sentiment word is amplified while others are mixed.
    assert capped > plain > 0
    # When every word is ALL CAPS, no amplification is applied.
    assert analyzer.polarity_scores("GREAT NEWS") == analyzer.polarity_scores(
        "great news"
    )


def test_repeated_keyword_matches_accumulate_sentiment():
    """Repeating a sentiment keyword increases the compound score."""
    analyzer = framing._analyzer
    one = analyzer.polarity_scores("good")["compound"]
    two = analyzer.polarity_scores("good good")["compound"]
    three = analyzer.polarity_scores("good good good")["compound"]
    assert 0 < one < two < three <= 1

    bad_one = analyzer.polarity_scores("terrible")["compound"]
    bad_two = analyzer.polarity_scores("terrible terrible")["compound"]
    assert -1 <= bad_two < bad_one < 0


def test_repeated_keywords_in_one_headline_still_diverge(conn):
    """A headline repeating sentiment keywords is scored, not deduplicated."""
    sid = _add_story(conn, "Repeated Keywords", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "great great great victory")
    _add_headline(conn, sid, "FOX News Latest", "terrible disaster")

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    # Repeated keywords push the left score higher than a single "great".
    assert d.left_sentiment > 0.9
    assert d.right_sentiment < -0.7
    assert d.divergence > 1.7


def test_keyword_free_titles_score_exactly_neutral(conn):
    """Titles without sentiment keywords score exactly 0.0 and still count."""
    sid = _add_story(conn, "Neutral Coverage", sources=2)
    _add_headline(conn, sid, "CNN Top Stories", "Congress meets on Tuesday")
    _add_headline(conn, sid, "FOX News Latest", "Committee agenda published Thursday")

    results = analyze_framing(conn, min_sources=2, min_divergence=0.0)
    assert len(results) == 1
    d = results[0]
    assert d.left_headline_count == 1
    assert d.right_headline_count == 1
    assert d.left_sentiment == 0.0
    assert d.right_sentiment == 0.0
    assert d.divergence == 0.0
    # Zero divergence passes the 0.0 threshold but not any positive one.
    assert analyze_framing(conn, min_sources=2, min_divergence=0.001) == []
