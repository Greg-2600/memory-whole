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


if __name__ == "__main__":
    unittest.main()
