"""Deterministic offline edge-case tests for the clustering pipeline.

Covers empty input, single items, identical and near-duplicate headlines,
similarity threshold boundaries, and unicode/punctuation-heavy text. All
tests run fully offline: optional dependencies (faiss, HDBSCAN, embedding
models) are never imported and similarity scoring is mocked where exact
boundary behaviour matters.
"""

import unittest
from unittest import mock

import numpy as np

import clustering

NO_EMBEDDINGS = clustering.ClusterSettings(use_embeddings=False)


class TestEmptyInput(unittest.TestCase):
    """Empty input must short-circuit before any vectorization happens."""

    def test_empty_entries_return_no_clusters(self) -> None:
        with mock.patch.object(clustering, "_vectorize_texts") as vectorize:
            self.assertEqual(clustering.cluster_entries([]), [])

        vectorize.assert_not_called()

    def test_empty_headlines_return_no_clusters(self) -> None:
        with mock.patch.object(clustering, "_vectorize_texts") as vectorize:
            self.assertEqual(clustering.cluster_headlines([]), [])

        vectorize.assert_not_called()

    def test_empty_input_ignores_custom_settings_and_min_cluster_size(self) -> None:
        settings = clustering.ClusterSettings(min_cluster_size=10, use_embeddings=False)

        for kwargs in (
            {"settings": settings},
            {"min_cluster_size": 10, "settings": settings},
        ):
            with self.subTest(kwargs=sorted(kwargs)):
                self.assertEqual(clustering.cluster_entries([], **kwargs), [])


class TestSingleItem(unittest.TestCase):
    """A single headline is always returned as a one-member group."""

    def test_single_entry_clusters_as_singleton(self) -> None:
        entries = [{"title": "A single headline", "summary": "", "_feed_name": "A"}]

        self.assertEqual(
            clustering.cluster_entries(entries, settings=NO_EMBEDDINGS),
            [[0]],
        )

    def test_single_headline_row_clusters_as_singleton(self) -> None:
        rows = [{"title": "A single headline", "summary": "Body", "url": "http://x"}]

        self.assertEqual(
            clustering.cluster_headlines(rows, settings=NO_EMBEDDINGS),
            [[0]],
        )

    def test_single_entry_without_title_keeps_untitled_fallback(self) -> None:
        record = clustering._record_from_entry({"summary": "Only a summary"})

        self.assertEqual(record.title, "Untitled")
        self.assertEqual(record.normalized_title, "untitled")
        self.assertEqual(
            clustering.cluster_entries(
                [{"summary": "Only a summary"}], settings=NO_EMBEDDINGS
            ),
            [[0]],
        )


class TestIdenticalItems(unittest.TestCase):
    """Byte-identical and normalized-identical items always group together."""

    def test_many_identical_entries_form_one_cluster(self) -> None:
        entries = [
            {"title": "Same story", "summary": "Same body", "_feed_name": f"F{i}"}
            for i in range(4)
        ]

        self.assertEqual(
            clustering.cluster_entries(entries, settings=NO_EMBEDDINGS),
            [[0, 1, 2, 3]],
        )

    def test_identical_headline_rows_group_together(self) -> None:
        rows = [
            {
                "title": "Storm hits coast",
                "summary": "Identical coverage",
                "url": f"http://example.com/{i}",
                "published_at": "2024-05-17T00:00:00Z",
            }
            for i in range(3)
        ]

        self.assertEqual(
            clustering.cluster_headlines(rows, settings=NO_EMBEDDINGS),
            [[0, 1, 2]],
        )

    def test_missing_title_duplicates_bucket_as_untitled(self) -> None:
        entries = [{"summary": "No title here"}, {"summary": "No title here"}]
        vectors = np.eye(2, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(entries)

        # Both rows fall back to the "Untitled" title, so normalized-title
        # bucketing keeps them together even without any similarity signal.
        self.assertEqual(groups, [[0, 1]])

    def test_identical_titles_with_divergent_bodies_still_group(self) -> None:
        entries = [
            {"title": "Storm hits coast", "summary": "x" * 5000, "_feed_name": "A"},
            {"title": "Storm hits coast", "summary": "y" * 5000, "_feed_name": "B"},
        ]
        vectors = np.eye(2, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(entries, settings=NO_EMBEDDINGS)

        # Bounded (and very different) bodies cannot break the exact-title
        # duplicate guarantee.
        self.assertEqual(groups, [[0, 1]])


class TestNearDuplicateItems(unittest.TestCase):
    """Near-duplicate headlines merge; close-but-below items stay apart."""

    def test_typo_variant_clusters_with_original_end_to_end(self) -> None:
        entries = [
            {
                "title": "Senate passes infrastructure bill",
                "summary": "",
                "_feed_name": "A",
            },
            {
                "title": "Senate passes infrastructre bill",
                "summary": "",
                "_feed_name": "B",
            },
            {
                "title": "Markets rally on tech earnings",
                "summary": "",
                "_feed_name": "C",
            },
        ]

        self.assertEqual(
            clustering.cluster_entries(entries, settings=NO_EMBEDDINGS),
            [[0, 1], [2]],
        )

    def test_near_identical_vectors_merge_when_lexical_overlap_is_high(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(
                clustering, "_nearest_neighbor_pairs", return_value=[(0, 1, 0.99)]
            ),
            mock.patch.object(clustering, "_lexical_similarity", return_value=99.0),
        ):
            groups = clustering.cluster_entries(entries, settings=NO_EMBEDDINGS)

        self.assertEqual(groups, [[0, 1]])

    def test_high_semantic_score_without_lexical_overlap_stays_separate(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(
                clustering, "_nearest_neighbor_pairs", return_value=[(0, 1, 0.99)]
            ),
            mock.patch.object(clustering, "_lexical_similarity", return_value=10.0),
        ):
            groups = clustering.cluster_entries(entries, settings=NO_EMBEDDINGS)

        # A near-perfect vector match alone is not enough: lexical similarity
        # must clear semantic_lexical_threshold (30.0) for a semantic merge.
        self.assertEqual(groups, [[0], [1]])


class TestThresholdBoundaries(unittest.TestCase):
    """Similarity comparisons are inclusive at the configured thresholds."""

    def test_semantic_threshold_is_inclusive(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)
        threshold = 0.55

        cases = [
            (threshold, [[0, 1]]),
            (float(np.nextafter(threshold, np.inf)), [[0, 1]]),
            (float(np.nextafter(threshold, -np.inf)), [[0], [1]]),
        ]

        for score, expected in cases:
            with self.subTest(score=score):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, "tfidf"),
                    ),
                    mock.patch.object(
                        clustering,
                        "_nearest_neighbor_pairs",
                        return_value=[(0, 1, score)],
                    ),
                    # Hold lexical at the semantic floor so only the semantic
                    # boundary is under test.
                    mock.patch.object(
                        clustering,
                        "_lexical_similarity",
                        return_value=30.0,
                    ),
                ):
                    groups = clustering.cluster_entries(entries)

                self.assertEqual(groups, expected)

    def test_lexical_threshold_is_inclusive(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)
        threshold = 92.0

        cases = [
            (threshold, [[0, 1]]),
            (float(np.nextafter(threshold, np.inf)), [[0, 1]]),
            (float(np.nextafter(threshold, -np.inf)), [[0], [1]]),
        ]

        for score, expected in cases:
            with self.subTest(lexical=score):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, "tfidf"),
                    ),
                    # Semantic score far below the threshold: only the lexical
                    # path can merge these items.
                    mock.patch.object(
                        clustering,
                        "_nearest_neighbor_pairs",
                        return_value=[(0, 1, 0.0)],
                    ),
                    mock.patch.object(
                        clustering, "_lexical_similarity", return_value=score
                    ),
                ):
                    groups = clustering.cluster_entries(entries)

                self.assertEqual(groups, expected)

    def test_semantic_lexical_threshold_is_inclusive(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)
        threshold = 30.0

        cases = [
            (threshold, [[0, 1]]),
            (float(np.nextafter(threshold, np.inf)), [[0, 1]]),
            (float(np.nextafter(threshold, -np.inf)), [[0], [1]]),
        ]

        for score, expected in cases:
            with self.subTest(lexical=score):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, "tfidf"),
                    ),
                    mock.patch.object(
                        clustering,
                        "_nearest_neighbor_pairs",
                        return_value=[(0, 1, 0.9)],
                    ),
                    mock.patch.object(
                        clustering, "_lexical_similarity", return_value=score
                    ),
                ):
                    groups = clustering.cluster_entries(entries)

                self.assertEqual(groups, expected)

    def test_vector_mode_selects_matching_semantic_threshold(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)
        settings = clustering.ClusterSettings(
            use_embeddings=False,
            semantic_threshold_embeddings=0.10,
            semantic_threshold_tfidf=0.90,
        )

        # Score 0.5 with healthy lexical overlap only clears the embeddings
        # threshold (0.10), never the stricter TF-IDF threshold (0.90).
        cases = [("embeddings", [[0, 1]]), ("tfidf", [[0], [1]])]

        for mode, expected in cases:
            with self.subTest(mode=mode):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, mode),
                    ),
                    mock.patch.object(
                        clustering,
                        "_nearest_neighbor_pairs",
                        return_value=[(0, 1, 0.5)],
                    ),
                    mock.patch.object(
                        clustering, "_lexical_similarity", return_value=50.0
                    ),
                ):
                    groups = clustering.cluster_entries(entries, settings=settings)

                self.assertEqual(groups, expected)

    def test_component_at_min_cluster_size_boundary_invokes_refinement(self) -> None:
        vectors = np.eye(3, dtype=np.float32)
        settings = clustering.ClusterSettings(min_cluster_size=2, use_embeddings=False)
        dbscan_cls = mock.Mock()

        def fake_dbscan(**kwargs):
            dbscan_cls(**kwargs)
            return mock.Mock(
                fit_predict=lambda _data: np.asarray([0, 0, -1], dtype=int)
            )

        with (
            mock.patch.object(clustering, "_HAS_HDBSCAN", False),
            mock.patch.object(clustering, "DBSCAN", side_effect=fake_dbscan),
        ):
            groups = clustering._split_component([0, 1, 2], vectors, "tfidf", settings)

        # max(min_cluster_size + 1, 3) == 3, so a three-item component is
        # refined; the noise point is peeled off into its own group.
        self.assertEqual(groups, [[0, 1], [2]])
        kwargs = dbscan_cls.call_args.kwargs
        self.assertEqual(kwargs["eps"], 0.45)
        self.assertEqual(kwargs["min_samples"], 2)

    def test_component_below_min_cluster_size_boundary_skips_refinement(self) -> None:
        vectors = np.eye(2, dtype=np.float32)
        settings = clustering.ClusterSettings(min_cluster_size=4, use_embeddings=False)

        with (
            mock.patch.object(clustering, "_HAS_HDBSCAN", True),
            mock.patch.object(clustering, "_hdbscan", mock.Mock()),
            mock.patch.object(clustering, "DBSCAN", mock.Mock()) as dbscan_cls,
        ):
            groups = clustering._split_component([0, 1], vectors, "tfidf", settings)

        # max(min_cluster_size + 1, 3) == 5, so a two-item component is
        # returned as-is without invoking either refiner.
        self.assertEqual(groups, [[0, 1]])
        dbscan_cls.assert_not_called()


class TestUnicodeAndPunctuation(unittest.TestCase):
    """Unicode, emoji, and punctuation-heavy text stays deterministic."""

    def test_normalize_title_strips_non_ascii_letters(self) -> None:
        cases = [
            ("Café crisis deepens", "caf crisis deepens"),
            ("Ευρωπαϊκή Ένωση", ""),
            ("地震 沿海地区", ""),
            ("WILDbEr--BeASTS!!!", "wildber beasts"),
            ("Storm... HITS THE COAST!!", "storm hits the coast"),
        ]

        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(clustering._normalize_title(raw), expected)

    def test_normalize_title_keeps_latin_prefix_after_emoji(self) -> None:
        # The wire-prefix regex only fires at the very start of the string,
        # so a leading emoji prevents "Breaking:" from being folded away.
        self.assertEqual(
            clustering._normalize_title("🚨 Breaking: Storm 🌊 hits coast"),
            "breaking storm hits coast",
        )

    def test_punctuation_only_variants_cluster_end_to_end(self) -> None:
        entries = [
            {"title": "STORM... HITS THE COAST!!", "summary": "", "_feed_name": "A"},
            {"title": "storm, hits--the coast?", "summary": "", "_feed_name": "B"},
            {
                "title": "Markets rally on tech earnings",
                "summary": "",
                "_feed_name": "C",
            },
        ]

        self.assertEqual(
            clustering.cluster_entries(entries, settings=NO_EMBEDDINGS),
            [[0, 1], [2]],
        )

    def test_identical_cjk_titles_cluster_end_to_end(self) -> None:
        entries = [
            {"title": "地震 沿海地区", "summary": "", "_feed_name": "A"},
            {"title": "地震 沿海地区", "summary": "", "_feed_name": "B"},
            {"title": "Storm hits coast", "summary": "", "_feed_name": "C"},
        ]

        # CJK titles normalize to an empty string (no title bucket), but the
        # vector and lexical paths still group the identical duplicates.
        self.assertEqual(
            clustering.cluster_entries(entries, settings=NO_EMBEDDINGS),
            [[0, 1], [2]],
        )

    def test_combine_text_strips_html_and_unescapes_unicode(self) -> None:
        text = clustering._combine_text(
            "Storm <b>hits</b> coast", "Café &amp; coastal  communities — updates"
        )

        self.assertEqual(text, "Storm hits coast Café & coastal communities — updates")

    def test_bound_clustering_text_boundary_is_inclusive(self) -> None:
        limit = clustering.MAX_CLUSTERING_TEXT_CHARS

        exact = "a" * limit
        self.assertEqual(clustering._bound_clustering_text(exact), exact)

        over = "a" * (limit + 1)
        self.assertEqual(clustering._bound_clustering_text(over), exact)

        shorter = "a" * (limit - 1)
        self.assertEqual(clustering._bound_clustering_text(shorter), shorter)

    def test_bound_clustering_text_counts_characters_not_bytes(self) -> None:
        limit = clustering.MAX_CLUSTERING_TEXT_CHARS
        text = "é" * (limit + 100)

        bounded = clustering._bound_clustering_text(text)

        self.assertEqual(len(bounded), limit)
        self.assertEqual(bounded, "é" * limit)


if __name__ == "__main__":
    unittest.main()
