"""Framing analysis for Memory Whole.

Detects sentiment divergence across political leans for each story.
Uses VADER (rule-based) sentiment on headlines grouped by lean, then
flags stories where left-leaning and right-leaning outlets frame the
same event with significantly different tone.
"""

from __future__ import annotations

import heapq
import sqlite3
from dataclasses import dataclass, field

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

import db
from utils import LEFT_LEANS, RIGHT_LEANS, lean_for_source

_analyzer = SentimentIntensityAnalyzer()

# Dashboard rendering only uses the most extreme sentiment samples per side
# (at most 8 spectrum dots and 6 headline rows), while the averages and counts
# cover every headline. Retain a bounded number of low/high extremes per side
# so a story with thousands of headlines does not keep every parsed headline
# tuple alive in memory.
MAX_RETAINED_HEADLINES_PER_SIDE = 16


@dataclass
class FramingDivergence:
    """A story where left and right frame it very differently."""

    story_id: int
    title: str
    importance_score: float
    left_sentiment: float  # mean compound score [-1, 1]
    right_sentiment: float
    center_sentiment: float
    divergence: float  # abs(left - right)
    left_headlines: list[tuple[str, str, float]] = field(
        default_factory=list
    )  # (source, title, score)
    right_headlines: list[tuple[str, str, float]] = field(default_factory=list)
    left_headline_count: int = 0
    right_headline_count: int = 0


class _BoundedHeadlines:
    """Stream sentiment scores while retaining only low/high extremes."""

    def __init__(self, limit: int = MAX_RETAINED_HEADLINES_PER_SIDE) -> None:
        self._limit = max(1, limit)
        self._half = max(1, self._limit // 2)
        self._low: list[tuple[float, int, str, str]] = []
        self._high: list[tuple[float, int, str, str]] = []
        self.count = 0
        self._total = 0.0

    def add(self, source: str, title: str, score: float) -> None:
        idx = self.count
        self.count += 1
        self._total += score

        # Keep the lowest keys by (score, insertion order) so stable ties
        # match sorting the full list by score.
        low_item = (-score, -idx, source, title)
        if len(self._low) < self._half:
            heapq.heappush(self._low, low_item)
        elif low_item > self._low[0]:
            heapq.heapreplace(self._low, low_item)

        high_item = (score, idx, source, title)
        if len(self._high) < self._half:
            heapq.heappush(self._high, high_item)
        elif high_item > self._high[0]:
            heapq.heapreplace(self._high, high_item)

    @property
    def mean(self) -> float:
        return self._total / self.count if self.count else 0.0

    def headlines(self) -> list[tuple[str, str, float]]:
        if not self.count:
            return []
        selected: dict[int, tuple[float, int, str, str]] = {}
        for neg_score, neg_idx, source, title in self._low:
            score = -neg_score
            idx = -neg_idx
            selected[idx] = (score, idx, source, title)
        for score, idx, source, title in self._high:
            selected[idx] = (score, idx, source, title)
        ordered = sorted(selected.values(), key=lambda item: (item[0], item[1]))
        return [(source, title, score) for score, _, source, title in ordered]


def analyze_framing(
    conn: sqlite3.Connection,
    *,
    min_sources: int = 3,
    min_divergence: float = 0.25,
    lookback_days: int = 14,
    reference_date: str | None = None,
) -> list[FramingDivergence]:
    """Find stories with significant sentiment divergence between left and right.

    Args:
        conn: Database connection.
        min_sources: Minimum total sources for a story to be analyzed.
        min_divergence: Minimum abs(left_compound - right_compound) to flag.
        lookback_days: Only consider stories active within this window.
        reference_date: ISO date string for "today" (default: actual today).

    Returns:
        List of FramingDivergence, sorted by divergence descending.
    """
    # Get stories with enough coverage in the lookback window
    stories = conn.execute(
        """SELECT s.id, s.representative_title, s.importance_score,
                  (SELECT COUNT(DISTINCT h.source)
                   FROM headlines h
                   WHERE h.story_id = s.id
                     AND h.source NOT LIKE ? || '%') AS source_count
           FROM stories s
           WHERE source_count >= ?
             AND s.last_seen >= date(COALESCE(?, 'now'), ?)
           ORDER BY s.importance_score DESC""",
        (
            db.ARTIFACT_SOURCE_PREFIX,
            min_sources,
            reference_date,
            f"-{lookback_days} days",
        ),
    ).fetchall()

    results: list[FramingDivergence] = []

    for story in stories:
        sid = story["id"]

        left = _BoundedHeadlines()
        right = _BoundedHeadlines()
        center_count = 0
        center_total = 0.0

        for hl in db.iter_story_headlines(conn, sid):
            title = hl["title"] or ""
            source = hl["source"] or ""
            if not title:
                continue

            compound = _analyzer.polarity_scores(title)["compound"]
            lean = lean_for_source(source)

            if lean in LEFT_LEANS:
                left.add(source, title, compound)
            elif lean in RIGHT_LEANS:
                right.add(source, title, compound)
            else:
                center_count += 1
                center_total += compound

        # Need headlines from both sides to compare
        if not left.count or not right.count:
            continue

        left_avg = left.mean
        right_avg = right.mean
        center_avg = center_total / center_count if center_count else 0.0
        div = abs(left_avg - right_avg)

        if div >= min_divergence:
            results.append(
                FramingDivergence(
                    story_id=sid,
                    title=story["representative_title"] or "Story",
                    importance_score=float(story["importance_score"]),
                    left_sentiment=round(left_avg, 3),
                    right_sentiment=round(right_avg, 3),
                    center_sentiment=round(center_avg, 3),
                    divergence=round(div, 3),
                    left_headlines=left.headlines(),
                    right_headlines=right.headlines(),
                    left_headline_count=left.count,
                    right_headline_count=right.count,
                )
            )

    results.sort(key=lambda r: r.divergence, reverse=True)
    return results
