"""Tests for the read-only --export-csv CLI flag.

Covers the CSV header and column order, row values from a seeded temporary
database, the default and custom output paths, an empty database (header only),
and the missing-database error path. Also covers edge cases: titles containing
commas, quotes, and newlines, unicode titles, NULL values in optional columns,
and stories without headlines. All tests are offline: no feed fetches,
no SMTP/webhook calls, and the database is never written by the export.
"""

import contextlib
import csv
import io
import json
import sqlite3
import sys

import pytest

import db
import rss_reader

CSV_COLUMNS = [
    "id",
    "slug",
    "representative_title",
    "status",
    "first_seen",
    "last_seen",
    "peak_date",
    "peak_source_count",
    "importance_score",
    "source_count",
    "mention_count",
]


def _write_config(root):
    """Write a minimal valid config into the temporary root."""
    config_path = root / "feeds.yaml"
    config_path.write_text(
        """
feeds:
  - name: Example
    url: https://example.com/rss
""".strip() + "\n",
        encoding="utf-8",
    )
    return config_path


def _seed_db(db_path):
    """Create a temporary database with two stories and matching headlines."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect(db_path)
    try:
        db.init_db(conn)
        conn.executemany(
            """INSERT INTO stories
               (id, slug, representative_title, first_seen, last_seen,
                peak_date, peak_source_count, status, importance_score)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    1,
                    "big-story",
                    "Big Story",
                    "2026-01-01",
                    "2026-01-05",
                    "2026-01-04",
                    3,
                    "active",
                    12.5,
                ),
                (
                    2,
                    "small-story",
                    "Small Story",
                    "2026-01-02",
                    "2026-01-03",
                    None,
                    1,
                    "gone",
                    4.0,
                ),
            ],
        )
        conn.executemany(
            """INSERT INTO headlines
               (url, title, source, published_at, first_seen, last_seen,
                story_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    "https://a.example/1",
                    "Big Story A",
                    "Alpha",
                    "2026-01-01",
                    "2026-01-01",
                    "2026-01-05",
                    1,
                ),
                (
                    "https://b.example/1",
                    "Big Story B",
                    "Beta",
                    "2026-01-02",
                    "2026-01-02",
                    "2026-01-04",
                    1,
                ),
                (
                    "https://s.example/1",
                    "Small Story",
                    "Gamma",
                    "2026-01-02",
                    "2026-01-02",
                    "2026-01-03",
                    2,
                ),
                # Artifact pseudo-source headline: must not affect the counts.
                (
                    "https://d.example/1",
                    "Big Story compiled digest",
                    db.ARTIFACT_SOURCE_PREFIX,
                    "2026-01-05",
                    "2026-01-05",
                    "2026-01-05",
                    1,
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _seed_story_rows(db_path, rows):
    """Create a temporary database and insert raw story rows.

    Each row is a mapping of column name to value; columns that exist in the
    schema but are omitted (or set to None) stay NULL.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect(db_path)
    try:
        db.init_db(conn)
        for row in rows:
            columns = list(row)
            placeholders = ", ".join("?" for _ in columns)
            conn.execute(
                f"INSERT INTO stories ({', '.join(columns)}) "
                f"VALUES ({placeholders})",
                [row[column] for column in columns],
            )
        conn.commit()
    finally:
        conn.close()


def _read_export_rows(root):
    """Read the default export CSV and return its rows."""
    with (root / "output" / "stories.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def _run_cli(root, monkeypatch, *extra_args):
    """Run `rss_reader.main()` against a temporary root; return stdout/stderr."""
    argv = [
        "rss_reader.py",
        "--config",
        str(_write_config(root)),
        "--output-dir",
        str(root / "output"),
        *extra_args,
    ]
    monkeypatch.setattr(sys, "argv", argv)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rss_reader.main()
    return out.getvalue(), err.getvalue()


def test_header_and_column_order(tmp_path, monkeypatch):
    """The CSV has exactly the documented columns, in order."""
    _seed_db(tmp_path / "output" / "memory_whole.db")
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported 2 stories to {csv_path}" in out
    with csv_path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames == CSV_COLUMNS
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["slug"] == "big-story"
    assert rows[1]["slug"] == "small-story"


def test_row_values(tmp_path, monkeypatch):
    """Row values match the database, ordered by importance_score desc."""
    _seed_db(tmp_path / "output" / "memory_whole.db")
    _run_cli(tmp_path, monkeypatch, "--export-csv")

    with (tmp_path / "output" / "stories.csv").open(
        encoding="utf-8", newline=""
    ) as file:
        rows = list(csv.DictReader(file))

    first, second = rows
    assert first["id"] == "1"
    assert first["representative_title"] == "Big Story"
    assert first["status"] == "active"
    assert first["first_seen"] == "2026-01-01"
    assert first["last_seen"] == "2026-01-05"
    assert first["peak_date"] == "2026-01-04"
    assert first["peak_source_count"] == "3"
    assert float(first["importance_score"]) == 12.5
    # source_count/mention_count exclude digest artifact pseudo-sources
    assert first["source_count"] == "2"
    assert first["mention_count"] == "2"

    assert second["id"] == "2"
    assert second["slug"] == "small-story"
    assert second["status"] == "gone"
    assert second["peak_date"] == ""
    assert second["peak_source_count"] == "1"
    assert float(second["importance_score"]) == 4.0
    assert second["source_count"] == "1"
    assert second["mention_count"] == "1"


def test_default_path_is_output_dir_stories_csv(tmp_path, monkeypatch):
    """With no path argument, the CSV lands at <output-dir>/stories.csv."""
    _seed_db(tmp_path / "output" / "memory_whole.db")
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported 2 stories to {csv_path}" in out
    assert csv_path.exists()


def test_custom_path_with_nested_parent(tmp_path, monkeypatch):
    """A custom path is honoured and its parent directory is created."""
    _seed_db(tmp_path / "output" / "memory_whole.db")
    target = tmp_path / "exports" / "nested" / "stories.csv"
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv", str(target))

    assert f"Exported 2 stories to {target}" in out
    assert target.exists()
    with target.open(encoding="utf-8", newline="") as file:
        assert list(csv.DictReader(file))[0]["slug"] == "big-story"


def test_empty_database_writes_header_only(tmp_path, monkeypatch):
    """An initialised but empty database yields just the header row."""
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    conn = db.connect(tmp_path / "output" / "memory_whole.db")
    try:
        db.init_db(conn)
    finally:
        conn.close()
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported 0 stories to {csv_path}" in out
    with csv_path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames == CSV_COLUMNS
        assert list(reader) == []


def test_missing_database_exits_1_without_creating_it(tmp_path, monkeypatch):
    """A missing database prints a clear message and exits with code 1."""
    missing = tmp_path / "output" / "memory_whole.db"
    argv = [
        "rss_reader.py",
        "--config",
        str(_write_config(tmp_path)),
        "--output-dir",
        str(tmp_path / "output"),
        "--export-csv",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    err = io.StringIO()
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(err),
        pytest.raises(SystemExit) as exc_info,
    ):
        rss_reader.main()

    assert exc_info.value.code == 1
    assert not missing.exists()
    assert "No database found" in err.getvalue()
    assert not (tmp_path / "output" / "stories.csv").exists()


def test_export_does_not_modify_database(tmp_path, monkeypatch):
    """Exporting is read-only: the database file is byte-for-byte unchanged."""
    db_path = tmp_path / "output" / "memory_whole.db"
    _seed_db(db_path)
    before = db_path.read_bytes()

    _run_cli(tmp_path, monkeypatch, "--export-csv", str(tmp_path / "custom.csv"))
    after = db_path.read_bytes()

    assert before == after
    conn = sqlite3.connect(str(db_path))
    try:
        stories = conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0]
        headlines = conn.execute("SELECT COUNT(*) FROM headlines").fetchone()[0]
    finally:
        conn.close()
    assert (stories, headlines) == (2, 4)


def test_titles_with_commas_quotes_and_newlines_roundtrip(tmp_path, monkeypatch):
    """Titles with commas, quotes, newlines, and empty strings round-trip."""
    titles = {
        "comma-story": "Crash, Burn, and Rebuild",
        "quote-story": 'He said "we are done"',
        "newline-story": "Line one\nLine two",
        "crlf-story": "Line one\r\nLine two",
        "empty-story": "",
    }
    rows = [
        {
            "slug": slug,
            "representative_title": title,
            "first_seen": "2026-01-01",
            "last_seen": "2026-01-02",
            "importance_score": 60 - 10 * index,
        }
        for index, (slug, title) in enumerate(titles.items())
    ]
    _seed_story_rows(tmp_path / "output" / "memory_whole.db", rows)
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported {len(titles)} stories to {csv_path}" in out

    exported = {
        row["slug"]: row["representative_title"] for row in _read_export_rows(tmp_path)
    }
    assert exported == titles

    # QUOTE_MINIMAL quoting and doubled quotes are visible in the raw file.
    with csv_path.open(encoding="utf-8", newline="") as file:
        raw = file.read()
    assert '"Crash, Burn, and Rebuild"' in raw
    assert '"He said ""we are done"""' in raw
    assert '"Line one\nLine two"' in raw


def test_unicode_titles_survive_roundtrip(tmp_path, monkeypatch):
    """Emoji, CJK, and accented titles round-trip as valid UTF-8."""
    titles = {
        "emoji-story": "📰 Breaking: 🚀 launch — ça va très bien",
        "cjk-story": "日本語のタイトル：政治と経済",
        "accents-story": "Über Élève naïve façade",
    }
    rows = [
        {
            "slug": slug,
            "representative_title": title,
            "first_seen": "2026-01-01",
            "last_seen": "2026-01-02",
            "importance_score": 30 - 10 * index,
        }
        for index, (slug, title) in enumerate(titles.items())
    ]
    _seed_story_rows(tmp_path / "output" / "memory_whole.db", rows)
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported {len(titles)} stories to {csv_path}" in out

    exported = {
        row["slug"]: row["representative_title"] for row in _read_export_rows(tmp_path)
    }
    assert exported == titles

    # The file is plain UTF-8 and keeps the unicode characters unescaped.
    with csv_path.open(encoding="utf-8", newline="") as file:
        raw = file.read()
    assert "📰" in raw
    assert "日本語のタイトル：政治と経済" in raw
    csv_path.read_bytes().decode("utf-8")


def test_null_optional_columns_export_as_empty(tmp_path, monkeypatch):
    """NULLs in optional columns export as empty cells; counts stay 0."""
    _seed_story_rows(
        tmp_path / "output" / "memory_whole.db",
        [
            {
                "slug": "null-fields-story",
                "representative_title": "Sparse Story",
                "first_seen": "2026-02-01",
                "last_seen": "2026-02-02",
                "peak_date": None,
                "peak_source_count": None,
                "status": None,
                "importance_score": None,
            }
        ],
    )
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    csv_path = tmp_path / "output" / "stories.csv"
    assert f"Exported 1 stories to {csv_path}" in out
    rows = _read_export_rows(tmp_path)

    assert len(rows) == 1
    row = rows[0]
    assert row["slug"] == "null-fields-story"
    assert row["peak_date"] == ""
    assert row["peak_source_count"] == ""
    assert row["status"] == ""
    assert row["importance_score"] == ""
    # COUNT aggregates never return NULL: a story without headlines is 0.
    assert row["source_count"] == "0"
    assert row["mention_count"] == "0"


def test_story_without_headlines_exported_with_zero_counts(tmp_path, monkeypatch):
    """A story with no headline rows still exports with zero counts."""
    _seed_story_rows(
        tmp_path / "output" / "memory_whole.db",
        [
            {
                "slug": "orphan-story",
                "representative_title": "Orphan Story",
                "first_seen": "2026-03-01",
                "last_seen": "2026-03-01",
            }
        ],
    )
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-csv")

    assert "Exported 1 stories to" in out
    rows = _read_export_rows(tmp_path)

    assert len(rows) == 1
    row = rows[0]
    assert row["representative_title"] == "Orphan Story"
    # Schema defaults apply where the INSERT omits the column.
    assert row["status"] == "active"
    assert row["peak_source_count"] == "0"
    assert row["peak_date"] == ""
    assert row["importance_score"] == "0.0"
    assert row["source_count"] == "0"
    assert row["mention_count"] == "0"


def test_json_export_preserves_values_nulls_and_order(tmp_path, monkeypatch):
    """JSON exports match CSV columns and story ordering, keeping native values."""
    _seed_db(tmp_path / "output" / "memory_whole.db")
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-json")

    target = tmp_path / "output" / "stories.json"
    assert f"Exported 2 stories to {target}" in out
    stories = json.loads(target.read_text(encoding="utf-8"))
    assert [list(story) for story in stories] == [CSV_COLUMNS, CSV_COLUMNS]
    assert [story["slug"] for story in stories] == ["big-story", "small-story"]
    assert stories[0]["id"] == 1
    assert stories[0]["importance_score"] == 12.5
    assert stories[0]["peak_source_count"] == 3
    assert stories[0]["source_count"] == 2
    assert stories[1]["peak_date"] is None
    assert stories[1]["importance_score"] == 4.0


def test_json_export_empty_database(tmp_path, monkeypatch):
    """An empty database produces an empty JSON array."""
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    conn = db.connect(tmp_path / "output" / "memory_whole.db")
    try:
        db.init_db(conn)
    finally:
        conn.close()
    out, _ = _run_cli(tmp_path, monkeypatch, "--export-json")

    target = tmp_path / "output" / "stories.json"
    assert f"Exported 0 stories to {target}" in out
    assert json.loads(target.read_text(encoding="utf-8")) == []


def test_json_export_preserves_unicode(tmp_path, monkeypatch):
    """JSON output is UTF-8 and writes unicode titles without escaping."""
    _seed_story_rows(
        tmp_path / "output" / "memory_whole.db",
        [
            {
                "slug": "unicode-story",
                "representative_title": "Café — 東京 📰",
                "first_seen": "2026-03-01",
                "last_seen": "2026-03-01",
            }
        ],
    )
    _run_cli(tmp_path, monkeypatch, "--export-json")

    target = tmp_path / "output" / "stories.json"
    content = target.read_text(encoding="utf-8")
    assert "Café — 東京 📰" in content
    assert json.loads(content)[0]["representative_title"] == "Café — 東京 📰"
