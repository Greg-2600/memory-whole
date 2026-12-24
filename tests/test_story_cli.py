"""Offline CLI tests for the read-only --story flag (issue #74)."""

import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import db
import rss_reader


def _write_config(root: Path) -> Path:
    config_path = root / "feeds.yaml"
    config_path.write_text(
        "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
        encoding="utf-8",
    )
    return config_path


def _seed_database(output_dir: Path) -> int:
    """Create one story with regular and legacy pseudo-source headlines."""
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "memory_whole.db"
    conn = db.connect(db_path)
    try:
        db.init_db(conn)
        story_id = db.create_story(
            conn,
            slug="climate-summit",
            title="Climate Summit Reaches Deal",
            first_seen="2026-01-01",
            last_seen="2026-01-03",
        )
        conn.execute(
            """UPDATE stories
               SET peak_date = '2026-01-02', peak_source_count = 2,
                   status = 'fading', importance_score = 4.25
               WHERE id = ?""",
            (story_id,),
        )
        headlines = [
            (
                "https://left.example/climate",
                "Climate Summit Reaches Historic Deal",
                "Left Outlet",
                "2026-01-02",
            ),
            (
                "https://right.example/climate",
                "Climate Plan Faces Opposition",
                "Right Outlet",
                "2026-01-03",
            ),
            (
                "https://archive.example/climate",
                "Legacy digest artifact headline",
                f"{db.ARTIFACT_SOURCE_PREFIX} - 2026-01-03",
                "2026-01-03",
            ),
            (
                "javascript:alert(1)",
                "Unsafe link headline",
                "Left Outlet",
                "2026-01-01",
            ),
        ]
        for url, title, source, day in headlines:
            db.upsert_headline(
                conn,
                url=url,
                title=title,
                source=source,
                published_at=day,
                first_seen=day,
                last_seen=day,
            )
            headline_id = conn.execute(
                "SELECT id FROM headlines WHERE url = ?", (url,)
            ).fetchone()["id"]
            db.assign_headline_to_story(conn, headline_id, story_id)
        conn.commit()
        return story_id
    finally:
        conn.close()


def _run_cli(tmp_path: Path, *extra: str) -> SimpleNamespace:
    """Run rss_reader.main() and capture output and pipeline mocks."""
    config_path = _write_config(tmp_path)
    output_dir = tmp_path / "output"
    stdout = io.StringIO()
    stderr = io.StringIO()
    argv = [
        "rss_reader.py",
        "--config",
        str(config_path),
        "--output-dir",
        str(output_dir),
        *extra,
    ]
    with (
        patch.object(sys, "argv", argv),
        patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
        patch("rss_reader.tracker.track_stories") as mock_track,
        patch("rss_reader.dashboard.generate") as mock_dashboard,
        patch("rss_reader.alerts.run_alerts") as mock_alerts,
        patch("rss_reader.digest.run_digest") as mock_digest,
        redirect_stdout(stdout),
        redirect_stderr(stderr),
    ):
        try:
            rss_reader.main()
        except SystemExit as exc:
            exit_code = exc.code
        else:
            exit_code = 0
    return SimpleNamespace(
        stdout=stdout.getvalue(),
        stderr=stderr.getvalue(),
        output_dir=output_dir,
        exit_code=exit_code,
        pipeline_mocks=(
            mock_fetch,
            mock_track,
            mock_dashboard,
            mock_alerts,
            mock_digest,
        ),
    )


def _assert_pipeline_not_called(result: SimpleNamespace) -> None:
    for mock in result.pipeline_mocks:
        mock.assert_not_called()


def test_story_lookup_by_id_prints_lifecycle_and_headlines(tmp_path: Path) -> None:
    story_id = _seed_database(tmp_path / "output")

    result = _run_cli(tmp_path, "--story", str(story_id))

    assert result.exit_code == 0
    assert "Title: Climate Summit Reaches Deal" in result.stdout
    assert "Slug: climate-summit" in result.stdout
    assert f"ID: {story_id}" in result.stdout
    assert "Status: fading" in result.stdout
    assert "First seen: 2026-01-01" in result.stdout
    assert "Last seen: 2026-01-03" in result.stdout
    assert "Peak date: 2026-01-02" in result.stdout
    assert "Peak source count: 2" in result.stdout
    assert "Importance score: 4.25" in result.stdout
    assert "Source count: 2" in result.stdout
    assert "Sources: Left Outlet, Right Outlet" in result.stdout
    assert (
        "2026-01-02  Left Outlet  Climate Summit Reaches Historic Deal  "
        "https://left.example/climate"
    ) in result.stdout
    assert "javascript:" not in result.stdout
    _assert_pipeline_not_called(result)


def test_story_lookup_by_slug(tmp_path: Path) -> None:
    _seed_database(tmp_path / "output")

    result = _run_cli(tmp_path, "--story", "climate-summit")

    assert result.exit_code == 0
    assert "Title: Climate Summit Reaches Deal" in result.stdout
    assert "Slug: climate-summit" in result.stdout
    _assert_pipeline_not_called(result)


def test_story_lookup_unknown_id_or_slug_exits_one(tmp_path: Path) -> None:
    _seed_database(tmp_path / "output")

    for identifier in ("999", "missing-story"):
        result = _run_cli(tmp_path, "--story", identifier)

        assert result.exit_code == 1
        assert f"no story found for: {identifier}" in result.stderr
        _assert_pipeline_not_called(result)


def test_story_excludes_artifact_pseudo_sources(tmp_path: Path) -> None:
    _seed_database(tmp_path / "output")

    result = _run_cli(tmp_path, "--story", "climate-summit")

    assert result.exit_code == 0
    assert db.ARTIFACT_SOURCE_PREFIX not in result.stdout
    assert "Legacy digest artifact headline" not in result.stdout
    assert "Source count: 2" in result.stdout


def test_story_missing_database_exits_one_without_creating_it(tmp_path: Path) -> None:
    result = _run_cli(tmp_path, "--story", "climate-summit")

    assert result.exit_code == 1
    assert "database not found" in result.stderr
    assert not result.output_dir.exists()
    _assert_pipeline_not_called(result)
