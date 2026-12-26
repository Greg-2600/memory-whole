"""Tests for the clustering pipeline."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import clustering


class TestHybridClustering(unittest.TestCase):
    """Verify hybrid clustering groups headlines correctly."""

    def test_semantic_vectors_group_related_headlines(self) -> None:
        entries = [
            {
                "title": "Massive earthquake hits California coast",
                "summary": "",
                "_feed_name": "A",
            },
            {
                "title": "California coast rattled by quake",
                "summary": "",
                "_feed_name": "B",
            },
            {
                "title": "Stock market rallies on tech earnings",
                "summary": "",
                "_feed_name": "C",
            },
        ]

        vectors = np.asarray(
            [
                [1.0, 0.0],
                [0.96, 0.04],
                [0.0, 1.0],
            ],
            dtype=np.float32,
        )

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "embeddings")
            ),
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_HAS_HDBSCAN", False),
            mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
        ):
            groups = clustering.cluster_entries(entries)

        self.assertEqual(groups, [[0, 1], [2]])

    def test_lexical_bucketing_keeps_duplicate_titles_together(self) -> None:
        entries = [
            {
                "title": "Breaking: Storm hits coast",
                "summary": "",
                "_feed_name": "A",
            },
            {
                "title": "Breaking storm hits coast!",
                "summary": "",
                "_feed_name": "B",
            },
            {
                "title": "Markets rally after earnings",
                "summary": "",
                "_feed_name": "C",
            },
        ]

        vectors = np.asarray(
            [
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float32,
        )

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "embeddings")
            ),
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_HAS_HDBSCAN", False),
            mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
        ):
            groups = clustering.cluster_entries(entries)

        self.assertEqual(groups[0], [0, 1])
        self.assertEqual(groups[1], [2])

    def test_semantic_similarity_requires_minimum_lexical_overlap(self) -> None:
        entries = [
            {
                "title": "Judge rejects legal effort to cancel White House's UFC event",
                "summary": "",
                "_feed_name": "A",
            },
            {
                "title": "Could Trump’s last-minute endorsement prevail in Georgia’s high-stakes Senate race?",
                "summary": "",
                "_feed_name": "B",
            },
        ]

        vectors = np.asarray(
            [
                [1.0, 0.0],
                [0.998, 0.002],
            ],
            dtype=np.float32,
        )

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "embeddings")
            ),
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_HAS_HDBSCAN", False),
            mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
        ):
            groups = clustering.cluster_entries(entries)

        self.assertEqual(groups, [[0], [1]])

    def test_hdbscan_refinement_splits_component_noise(self) -> None:
        entries = [
            {"title": "Story A one", "summary": "", "_feed_name": "A"},
            {"title": "Story A two", "summary": "", "_feed_name": "B"},
            {"title": "Story A three", "summary": "", "_feed_name": "C"},
        ]

        vectors = np.asarray(
            [
                [1.0, 0.0],
                [0.98, 0.02],
                [0.0, 1.0],
            ],
            dtype=np.float32,
        )

        class DummyHDBSCAN:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def fit_predict(self, _data):
                return np.asarray([0, 0, -1], dtype=int)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "embeddings")
            ),
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_HAS_HDBSCAN", True),
            mock.patch.object(
                clustering, "_hdbscan", SimpleNamespace(HDBSCAN=DummyHDBSCAN)
            ),
            mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
        ):
            groups = clustering.cluster_entries(entries)

        self.assertEqual(groups, [[0, 1], [2]])


class TestNearestNeighborBatching(unittest.TestCase):
    """Verify nearest-neighbor search is batched and streamed."""

    def test_nearest_neighbors_are_queried_in_chunks_lazily(self) -> None:
        query_sizes: list[int] = []

        class DummyNeighbors:
            def __init__(self, n_neighbors: int, metric: str):
                self.n_neighbors = n_neighbors
                self.metric = metric

            def fit(self, matrix: np.ndarray) -> "DummyNeighbors":
                self.matrix = matrix
                return self

            def kneighbors(self, query: np.ndarray):
                query_sizes.append(len(query))
                indices = np.tile(
                    np.arange(self.n_neighbors, dtype=int), (len(query), 1)
                )
                return np.zeros(indices.shape, dtype=np.float32), indices

        vectors = np.eye(5, dtype=np.float32)
        with (
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_NEAREST_NEIGHBOR_QUERY_CHUNK", 2),
            mock.patch.object(clustering, "NearestNeighbors", DummyNeighbors),
        ):
            pairs_iter = clustering._nearest_neighbor_pairs(vectors, neighbor_k=2)
            self.assertEqual(query_sizes, [])
            pairs = list(pairs_iter)

        self.assertEqual(query_sizes, [2, 2, 1])
        expected = []
        for row in range(5):
            for col in range(3):
                if col != row:
                    expected.append((row, col, 1.0))
        self.assertEqual(pairs, expected)

    def test_chunked_search_includes_neighbors_across_chunks(self) -> None:
        raw = np.asarray(
            [
                [1.0, 0.0, 0.0],
                [0.99, 0.14, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.99, 0.14],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float32,
        )
        vectors = raw / np.linalg.norm(raw, axis=1, keepdims=True)
        with (
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_NEAREST_NEIGHBOR_QUERY_CHUNK", 2),
        ):
            pairs = list(clustering._nearest_neighbor_pairs(vectors, neighbor_k=2))

        self.assertEqual(len(pairs), 10)
        lookup = {(left, right): score for left, right, score in pairs}
        self.assertIn((0, 1), lookup)
        self.assertIn((1, 0), lookup)
        self.assertIn((2, 3), lookup)
        self.assertIn((3, 2), lookup)
        self.assertGreater(lookup[(0, 1)], 0.9)


class TestBoundedTextVectorization(unittest.TestCase):
    """Verify TF-IDF input is bounded and stored in single precision."""

    def test_combine_text_caps_long_summary_length(self) -> None:
        title = "Major earthquake hits California coast"
        body = " ".join(f"detail{i}" for i in range(500))
        text = clustering._combine_text(title, body)
        self.assertEqual(len(text), clustering._MAX_CLUSTERING_TEXT_CHARS)
        self.assertTrue(text.startswith(title))

    def test_record_text_is_bounded_for_clustering(self) -> None:
        entry = {
            "title": "Major earthquake hits California coast",
            "summary": " ".join(f"word{i}" for i in range(1000)),
            "_feed_name": "Source",
        }
        record = clustering._record_from_entry(entry)
        self.assertLessEqual(len(record.text), clustering._MAX_CLUSTERING_TEXT_CHARS)

    def test_tfidf_vectorization_bounds_docs_and_returns_float32(self) -> None:
        long_docs = [
            "earthquake coast " + " ".join(f"filler{i}" for i in range(400)),
            "earthquake coast " + " ".join(f"other{i}" for i in range(400)),
            "stock market earnings " + " ".join(f"market{i}" for i in range(400)),
        ]
        seen_lengths: list[int] = []
        original = clustering.TfidfVectorizer

        def capture_vectorizer(*args, **kwargs):
            vectorizer = original(*args, **kwargs)
            fit_transform = vectorizer.fit_transform

            def wrapped_fit_transform(docs):
                seen_lengths.extend(len(doc) for doc in docs)
                return fit_transform(docs)

            vectorizer.fit_transform = wrapped_fit_transform
            return vectorizer

        with mock.patch.object(
            clustering, "TfidfVectorizer", side_effect=capture_vectorizer
        ):
            vectors, mode = clustering._vectorize_texts(
                long_docs, clustering.ClusterSettings(use_embeddings=False)
            )

        self.assertEqual(mode, "tfidf")
        self.assertEqual(vectors.dtype, np.float32)
        self.assertTrue(seen_lengths)
        self.assertLessEqual(max(seen_lengths), clustering._MAX_CLUSTERING_TEXT_CHARS)


class TestLazyEmbeddingImport(unittest.TestCase):
    """Verify heavy embedding imports happen only when embeddings are computed."""

    def test_importing_rss_reader_and_clustering_does_not_load_torch(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        code = (
            "import sys\n"
            "import clustering\n"
            "import rss_reader\n"
            "bad = [name for name in ('sentence_transformers', 'torch') "
            "if name in sys.modules]\n"
            "assert not bad, bad\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_clustering_falls_back_without_sentence_transformers(self) -> None:
        entries = [
            {
                "title": "Massive earthquake hits California coast",
                "summary": "",
                "_feed_name": "A",
            },
            {
                "title": "Massive earthquake hits California coast",
                "summary": "",
                "_feed_name": "B",
            },
            {
                "title": "Stock market rallies on tech earnings",
                "summary": "",
                "_feed_name": "C",
            },
        ]
        clustering._load_sentence_transformer.cache_clear()
        try:
            with (
                mock.patch.dict(sys.modules, {"sentence_transformers": None}),
                self.assertLogs("clustering", level="WARNING") as logs,
            ):
                vectors, mode = clustering._vectorize_texts(
                    [entry["title"] for entry in entries],
                    clustering.ClusterSettings(),
                )
                with (
                    mock.patch.object(clustering, "_HAS_FAISS", False),
                    mock.patch.object(clustering, "_HAS_HDBSCAN", False),
                    mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
                ):
                    groups = clustering.cluster_entries(entries)
        finally:
            clustering._load_sentence_transformer.cache_clear()

        self.assertEqual(mode, "tfidf")
        self.assertTrue(
            any("sentence-transformers" in line for line in logs.output),
            logs.output,
        )
        self.assertEqual(vectors.shape[0], len(entries))
        self.assertEqual(groups, [[0, 1], [2]])

    def test_lazy_import_uses_sentence_transformer_when_available(self) -> None:
        calls: list[object] = []

        class DummyModel:
            def __init__(self, model_name: str):
                calls.append(model_name)

            def encode(self, texts, show_progress_bar, normalize_embeddings):
                return [[1.0, 0.0] for _ in texts]

        fake_module = SimpleNamespace(SentenceTransformer=DummyModel)
        clustering._load_sentence_transformer.cache_clear()
        try:
            with (
                mock.patch.dict(sys.modules, {"sentence_transformers": fake_module}),
                mock.patch.dict(os.environ, {"MW_CLUSTER_MODEL": "dummy-model"}),
            ):
                vectors, mode = clustering._vectorize_texts(
                    ["first headline", "second headline"],
                    clustering.ClusterSettings(),
                )
        finally:
            clustering._load_sentence_transformer.cache_clear()

        self.assertEqual(calls, ["dummy-model"])
        self.assertEqual(mode, "embeddings")
        self.assertEqual(vectors.shape, (2, 2))

    def test_embeddings_are_encoded_in_bounded_batches_in_order(self) -> None:
        texts = [f"headline {index}" for index in range(5)]
        calls: list[tuple[list[str], bool, bool]] = []

        class DummyModel:
            def encode(self, batch, show_progress_bar, normalize_embeddings):
                items = list(batch)
                calls.append((items, show_progress_bar, normalize_embeddings))
                return [[float(text.rsplit(" ", 1)[1]), 1.0] for text in items]

        with (
            mock.patch.object(clustering, "_EMBEDDING_BATCH_SIZE", 2),
            mock.patch.object(
                clustering, "_load_sentence_transformer", return_value=DummyModel()
            ),
        ):
            vectors = clustering._sentence_transformer_embeddings(
                texts,
                clustering.ClusterSettings(embedding_model="dummy-model"),
            )

        self.assertIsNotNone(vectors)
        self.assertEqual(
            [batch for batch, _show, _normalize in calls],
            [texts[:2], texts[2:4], texts[4:]],
        )
        self.assertTrue(all(not show for _batch, show, _normalize in calls))
        self.assertTrue(all(normalize for _batch, _show, normalize in calls))
        self.assertEqual(vectors.shape, (5, 2))
        self.assertEqual(vectors[:, 0].tolist(), [0.0, 1.0, 2.0, 3.0, 4.0])

    def test_encode_failure_falls_back_to_tfidf_with_warning(self) -> None:
        class FailingModel:
            def encode(self, texts, show_progress_bar, normalize_embeddings):
                raise RuntimeError("encode boom")

        with (
            mock.patch.dict(
                os.environ,
                {"MW_USE_EMBEDDINGS": "1", "MW_CLUSTER_MODEL": "dummy-model"},
            ),
            mock.patch.object(
                clustering, "_load_sentence_transformer", return_value=FailingModel()
            ),
            self.assertLogs("clustering", level="WARNING") as logs,
        ):
            vectors, mode = clustering._vectorize_texts(
                ["first headline", "second headline"],
                clustering.ClusterSettings(),
            )

        self.assertEqual(mode, "tfidf")
        self.assertEqual(vectors.shape[0], 2)
        self.assertTrue(
            any("encode boom" in line and "TF-IDF" in line for line in logs.output),
            logs.output,
        )

    def test_model_load_failure_falls_back_to_tfidf_with_warning(self) -> None:
        class FailingSentenceTransformer:
            def __init__(self, model_name):
                raise RuntimeError("download disabled")

        fake_module = SimpleNamespace(SentenceTransformer=FailingSentenceTransformer)
        clustering._load_sentence_transformer.cache_clear()
        try:
            with (
                mock.patch.dict(sys.modules, {"sentence_transformers": fake_module}),
                mock.patch.dict(
                    os.environ,
                    {"MW_USE_EMBEDDINGS": "1", "MW_CLUSTER_MODEL": "dummy-model"},
                ),
                self.assertLogs("clustering", level="WARNING") as logs,
            ):
                vectors, mode = clustering._vectorize_texts(
                    ["first headline", "second headline"],
                    clustering.ClusterSettings(),
                )
        finally:
            clustering._load_sentence_transformer.cache_clear()

        self.assertEqual(mode, "tfidf")
        self.assertEqual(vectors.shape[0], 2)
        self.assertTrue(
            any(
                "dummy-model" in line
                and "download disabled" in line
                and "TF-IDF" in line
                for line in logs.output
            ),
            logs.output,
        )

    def test_mw_use_embeddings_enabled_loads_model_lazily(self) -> None:
        loaded: list[str] = []
        encode_calls: list[int] = []

        class DummyModel:
            def __init__(self, model_name):
                loaded.append(model_name)

            def encode(self, texts, show_progress_bar, normalize_embeddings):
                items = list(texts)
                encode_calls.append(len(items))
                return [[1.0, 0.0] for _ in items]

        fake_module = SimpleNamespace(SentenceTransformer=DummyModel)
        clustering._load_sentence_transformer.cache_clear()
        try:
            with (
                mock.patch.dict(sys.modules, {"sentence_transformers": fake_module}),
                mock.patch.dict(
                    os.environ,
                    {"MW_USE_EMBEDDINGS": "1", "MW_CLUSTER_MODEL": "dummy-model"},
                ),
            ):
                self.assertEqual(loaded, [])
                vectors, mode = clustering._vectorize_texts(
                    ["first headline", "second headline", "third headline"],
                    clustering.ClusterSettings(),
                )
                second_vectors, second_mode = clustering._vectorize_texts(
                    ["fourth headline"],
                    clustering.ClusterSettings(),
                )
        finally:
            clustering._load_sentence_transformer.cache_clear()

        self.assertEqual(loaded, ["dummy-model"])
        self.assertEqual(encode_calls, [3, 1])
        self.assertEqual(mode, "embeddings")
        self.assertEqual(second_mode, "embeddings")
        self.assertEqual(vectors.shape, (3, 2))
        self.assertEqual(second_vectors.shape, (1, 2))

    def test_embeddings_off_never_imports_heavy_dependencies(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        template = """
import sys

class BlockHeavyImports:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "sentence_transformers" or fullname.startswith(
            "sentence_transformers."
        ):
            raise AssertionError("unexpected import: " + fullname)
        if fullname == "torch" or fullname.startswith("torch."):
            raise AssertionError("unexpected import: " + fullname)
        return None

sys.meta_path.insert(0, BlockHeavyImports())

import clustering
import rss_reader

entries = [
    {{
        "title": "Massive earthquake hits California coast",
        "summary": "",
        "_feed_name": "A",
    }},
    {{
        "title": "Massive earthquake hits California coast",
        "summary": "",
        "_feed_name": "B",
    }},
    {{
        "title": "Stock market rallies on tech earnings",
        "summary": "",
        "_feed_name": "C",
    }},
]

groups = clustering.cluster_entries(entries{arg})
vectors, mode = clustering._vectorize_texts(
    [entry["title"] for entry in entries],
    {settings},
)
clusters = rss_reader.detect_important_clusters(entries{arg})
assert mode == "tfidf", mode
assert groups, groups
assert clusters, clusters
assert vectors.shape[0] == len(entries)
assert "sentence_transformers" not in sys.modules
assert "torch" not in sys.modules
"""
        cases = [
            (
                "env",
                {"MW_USE_EMBEDDINGS": "0"},
                "",
                "clustering.ClusterSettings()",
            ),
            (
                "config",
                {},
                ", use_embeddings=False",
                "clustering.ClusterSettings(use_embeddings=False)",
            ),
        ]
        for label, env_overrides, arg, settings in cases:
            with self.subTest(switch=label):
                env = os.environ.copy()
                env.pop("MW_USE_EMBEDDINGS", None)
                env.pop("MW_CLUSTER_MODEL", None)
                env.update(env_overrides)
                code = template.format(arg=arg, settings=settings)
                result = subprocess.run(
                    [sys.executable, "-c", code],
                    cwd=project_root,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class TestClusteringEdgeCases(unittest.TestCase):
    """Cover empty, singleton, duplicate-title, and threshold edge cases."""

    def test_empty_inputs_return_no_clusters_without_vectorizing(self) -> None:
        with mock.patch.object(clustering, "_vectorize_texts") as vectorize:
            self.assertEqual(clustering.cluster_entries([]), [])
            self.assertEqual(clustering.cluster_headlines([]), [])

        vectorize.assert_not_called()

    def test_single_entry_is_returned_as_a_singleton(self) -> None:
        entries = [
            {
                "title": "A single headline",
                "summary": "",
                "_feed_name": "A",
            }
        ]

        self.assertEqual(
            clustering.cluster_entries(
                entries, settings=clustering.ClusterSettings(use_embeddings=False)
            ),
            [[0]],
        )

    def test_normalized_duplicate_titles_cluster_without_neighbor_pairs(self) -> None:
        entries = [
            {"title": "Breaking: Storm hits coast", "summary": ""},
            {"title": "Storm hits coast", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(entries)

        self.assertEqual(groups, [[0, 1]])

    def test_semantic_and_lexical_thresholds_are_inclusive(self) -> None:
        entries = [
            {"title": "First unrelated headline", "summary": ""},
            {"title": "Second unrelated headline", "summary": ""},
        ]
        vectors = np.eye(2, dtype=np.float32)
        settings = clustering.ClusterSettings(
            semantic_threshold_embeddings=0.8,
            semantic_lexical_threshold=30.0,
            lexical_threshold=92.0,
        )
        # A semantic match also needs lexical similarity >= semantic_lexical_threshold
        # (30.0), so hold lexical at that boundary while varying the semantic score.
        cases = [
            (0.8, 30.0, [[0, 1]]),
            (float(np.nextafter(0.8, -np.inf)), 30.0, [[0], [1]]),
            (0.0, 92.0, [[0, 1]]),
            (0.0, float(np.nextafter(92.0, -np.inf)), [[0], [1]]),
        ]

        for semantic_score, lexical_score, expected in cases:
            with self.subTest(
                semantic_score=semantic_score, lexical_score=lexical_score
            ):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, "embeddings"),
                    ),
                    mock.patch.object(
                        clustering,
                        "_nearest_neighbor_pairs",
                        return_value=[(0, 1, semantic_score)],
                    ),
                    mock.patch.object(
                        clustering, "_lexical_similarity", return_value=lexical_score
                    ),
                ):
                    groups = clustering.cluster_entries(entries, settings=settings)

                self.assertEqual(groups, expected)

    def test_identical_titles_from_multiple_outlets_cluster_together(self) -> None:
        outlets = ["Left Wire", "Center Wire", "Right Wire"]
        entries = [
            {
                "title": "Storm hits coast",
                "summary": f"Coverage from {outlet}.",
                "_feed_name": outlet,
            }
            for outlet in outlets
        ]
        vectors = np.eye(3, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(
                entries, settings=clustering.ClusterSettings(use_embeddings=False)
            )

        # Exact-title duplicates stay together regardless of outlet, purely via
        # normalized-title bucketing.
        self.assertEqual(groups, [[0, 1, 2]])

    def test_normalize_title_folds_case_punctuation_and_prefixes(self) -> None:
        cases = [
            ("Storm Hits Coast", "storm hits coast"),
            ("STORM HITS COAST!", "storm hits coast"),
            ("Breaking: Storm hits coast", "storm hits coast"),
            ("UPDATE -- storm hits coast", "storm hits coast"),
            ("Storm -- hits, coast?!", "storm hits coast"),
            ("  Storm\thits\ncoast  ", "storm hits coast"),
            ("<b>Storm</b> hits coast", "storm hits coast"),
            ("   ", ""),
        ]

        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(clustering._normalize_title(raw), expected)

    def test_case_and_punctuation_variants_cluster_together(self) -> None:
        entries = [
            {"title": "STORM HITS COAST!", "summary": "", "_feed_name": "A"},
            {"title": "storm -- hits coast?", "summary": "", "_feed_name": "B"},
            {
                "title": "Update: Storm Hits Coast",
                "summary": "",
                "_feed_name": "C",
            },
        ]
        vectors = np.eye(3, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(entries)

        # All three titles normalize to the same bucket despite differing case,
        # punctuation, and leading wire prefixes.
        self.assertEqual(groups, [[0, 1, 2]])


class TestClusteringMissingMetadata(unittest.TestCase):
    """Cover rows and entries without source attribution or timestamps."""

    def test_headline_row_without_source_or_dates_defaults(self) -> None:
        record = clustering._record_from_headline({"title": "Storm hits coast"})

        self.assertEqual(record.title, "Storm hits coast")
        self.assertEqual(record.source, "")
        self.assertEqual(record.link, "")
        self.assertIsNone(record.date)

    def test_headline_row_missing_title_falls_back_to_untitled(self) -> None:
        record = clustering._record_from_headline({"summary": "Only a summary"})

        self.assertEqual(record.title, "Untitled")
        self.assertEqual(record.normalized_title, "untitled")
        self.assertEqual(record.text, "Untitled Only a summary")

    def test_headline_source_falls_back_to_feed_column(self) -> None:
        record = clustering._record_from_headline(
            {"title": "Storm hits coast", "feed": "Legacy Feed"}
        )

        self.assertEqual(record.source, "Legacy Feed")

    def test_headline_date_prefers_published_then_first_then_last_seen(self) -> None:
        cases = [
            (
                {
                    "published_at": "2024-05-17T00:00:00Z",
                    "first_seen": "2024-05-18",
                    "last_seen": "2024-05-19",
                },
                "2024-05-17T00:00:00Z",
            ),
            ({"first_seen": "2024-05-18", "last_seen": "2024-05-19"}, "2024-05-18"),
            ({"last_seen": "2024-05-19"}, "2024-05-19"),
            (
                {"published_at": "  ", "first_seen": "", "last_seen": "2024-05-19"},
                "2024-05-19",
            ),
            (
                {"published_at": None, "first_seen": None, "last_seen": None},
                None,
            ),
        ]

        for fields, expected in cases:
            with self.subTest(fields=fields):
                record = clustering._record_from_headline({"title": "T", **fields})
                self.assertEqual(record.date, expected)

    def test_entry_source_prefers_feed_name_then_url_then_source(self) -> None:
        cases = [
            (
                {"_feed_name": "Primary", "_feed_url": "https://a", "source": "Other"},
                "Primary",
            ),
            ({"_feed_url": "https://a", "source": "Other"}, "https://a"),
            ({"source": "Other"}, "Other"),
            ({}, ""),
        ]

        for fields, expected in cases:
            with self.subTest(fields=fields):
                record = clustering._record_from_entry({"title": "T", **fields})
                self.assertEqual(record.source, expected)

    def test_entry_date_prefers_parsed_timestamps_then_date_string(self) -> None:
        cases = [
            (
                {
                    "published_parsed": (2024, 5, 17, 12, 0, 0, 0, 0, 0),
                    "updated_parsed": (2024, 6, 1, 8, 30, 0, 0, 0, 0),
                    "date": "2020-01-01",
                },
                "2024-05-17",
            ),
            ({"updated_parsed": (2024, 6, 1, 8, 30, 0, 0, 0, 0)}, "2024-06-01"),
            (
                {
                    "published_parsed": (2024, 13, 45, 99, 99, 99, 0, 0, 0),
                    "date": "2020-01-01",
                },
                "2020-01-01",
            ),
            ({"date": "2020-01-01T00:00:00Z"}, "2020-01-01T00:00:00Z"),
            ({}, None),
        ]

        for fields, expected in cases:
            with self.subTest(fields=fields):
                record = clustering._record_from_entry({"title": "T", **fields})
                self.assertEqual(record.date, expected)

    def test_entries_without_source_or_timestamps_still_cluster(self) -> None:
        entries = [
            {"title": "Storm hits coast", "summary": ""},
            {"title": "Storm hits coast", "summary": ""},
            {"title": "Markets rally after earnings", "summary": ""},
        ]

        with (
            mock.patch.object(clustering, "_HAS_FAISS", False),
            mock.patch.object(clustering, "_HAS_HDBSCAN", False),
            mock.patch.object(clustering, "_HAS_RAPIDFUZZ", False),
        ):
            groups = clustering.cluster_entries(
                entries, settings=clustering.ClusterSettings(use_embeddings=False)
            )

        # Source and dates play no part in grouping; identical titles still
        # cluster through the TF-IDF fallback without any feed metadata.
        self.assertEqual(groups, [[0, 1], [2]])


class TestClusteringTieBreaking(unittest.TestCase):
    """Cover deterministic output ordering and equal-score tie handling."""

    def test_clusters_are_sorted_by_first_index(self) -> None:
        entries = [
            {"title": "Alpha story", "summary": ""},
            {"title": "Storm hits coast", "summary": ""},
            {"title": "Beta story", "summary": ""},
            {"title": "Storm hits coast", "summary": ""},
        ]
        vectors = np.eye(4, dtype=np.float32)

        with (
            mock.patch.object(
                clustering, "_vectorize_texts", return_value=(vectors, "tfidf")
            ),
            mock.patch.object(clustering, "_nearest_neighbor_pairs", return_value=[]),
        ):
            groups = clustering.cluster_entries(entries)

        # Groups come back sorted by their first member index, with the
        # merged duplicate component (1, 3) placed by that first member.
        self.assertEqual(groups, [[0], [1, 3], [2]])

    def test_equal_scores_produce_same_groups_in_any_pair_order(self) -> None:
        entries = [
            {"title": "First headline", "summary": ""},
            {"title": "Second headline", "summary": ""},
            {"title": "Third headline", "summary": ""},
        ]
        vectors = np.eye(3, dtype=np.float32)
        tied_pairs = [(0, 1, 0.9), (1, 2, 0.9)]

        # Tied similarity scores must not make the grouping depend on the
        # order in which candidate pairs are processed.
        for order in (tied_pairs, list(reversed(tied_pairs))):
            with self.subTest(order=order):
                with (
                    mock.patch.object(
                        clustering,
                        "_vectorize_texts",
                        return_value=(vectors, "tfidf"),
                    ),
                    mock.patch.object(
                        clustering, "_nearest_neighbor_pairs", return_value=order
                    ),
                    mock.patch.object(
                        clustering, "_lexical_similarity", return_value=100.0
                    ),
                ):
                    groups = clustering.cluster_entries(entries)

                self.assertEqual(groups, [[0, 1, 2]])

    def test_all_noise_labels_keep_component_together(self) -> None:
        groups = clustering._labels_to_groups(
            [0, 1, 2], np.asarray([-1, -1, -1], dtype=int)
        )

        # When refinement marks every point as noise, the component is kept
        # intact instead of being dropped.
        self.assertEqual(groups, [[0, 1, 2]])

    def test_mixed_noise_and_cluster_labels_split_component(self) -> None:
        groups = clustering._labels_to_groups(
            [0, 1, 2], np.asarray([0, -1, 0], dtype=int)
        )

        self.assertEqual(groups, [[0, 2], [1]])

    def test_components_below_min_cluster_size_skip_refinement(self) -> None:
        vectors = np.eye(2, dtype=np.float32)
        settings = clustering.ClusterSettings(min_cluster_size=2)
        hdbscan_cls = mock.Mock()
        dbscan_cls = mock.Mock()

        with (
            mock.patch.object(clustering, "_HAS_HDBSCAN", True),
            mock.patch.object(
                clustering, "_hdbscan", SimpleNamespace(HDBSCAN=hdbscan_cls)
            ),
            mock.patch.object(clustering, "DBSCAN", dbscan_cls),
        ):
            groups = clustering._split_component([0, 1], vectors, "tfidf", settings)

        # max(min_cluster_size + 1, 3) == 3, so a two-item component is
        # returned as-is without invoking HDBSCAN or DBSCAN.
        self.assertEqual(groups, [[0, 1]])
        hdbscan_cls.assert_not_called()
        dbscan_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
