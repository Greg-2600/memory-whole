"""Offline CLI tests for the read-only --search flag (issue #72).

Covers story and headline matching, case-insensitivity, LIKE wildcard
escaping, --limit handling, the no-match message, artifact pseudo-source
exclusion, and the missing-database error path. All tests use temporary
databases and never touch the network.
"""

import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import db
import rss_reader


def _write_config(root: Path) -> Path:
    config_path = root / "feeds.yaml"
    config_path.write_text(
        "feeds:\n  - name: Example\n    url: https://example.com/rss\n",
        encoding="utf-8",
    )
    return config_path


def _seed_database(output_dir: Path) -> Path:
    """Create a seeded memory_whole.db under *output_dir* and return its path."""
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "memory_whole.db"
    conn = db.connect(db_path)
    try:
        db.init_db(conn)
        climate_sid = db.create_story(
            conn,
            slug="climate-summit",
            title="Climate Summit Reaches Deal",
            first_seen="2026-01-01",
            last_seen="2026-01-03",
        )
        db.upsert_headline(
            conn,
            url="https://left.example/climate",
            title="Climate Summit Reaches Historic Deal",
            source="Left Outlet",
            published_at="2026-01-02",
            first_seen="2026-01-02",
            last_seen="2026-01-02",
            summary="Delegates agreed on emissions targets.",
        )
        hid = conn.execute(
            "SELECT id FROM headlines WHERE url = ?",
            ("https://left.example/climate",),
        ).fetchone()["id"]
        db.assign_headline_to_story(conn, hid, climate_sid)
        conn.execute(
            "UPDATE stories SET status = 'active' WHERE id = ?", (climate_sid,)
        )
        db.create_story(
            conn,
            slug="election-night",
            title="Election Night Results",
            first_seen="2026-02-01",
            last_seen="2026-02-01",
        )
        db.upsert_headline(
            conn,
            url="https://wire.example/election",
            title="Election Night: Close Races Across the Country",
            source="Wire Service",
            published_at="2026-02-01",
            first_seen="2026-02-01",
            last_seen="2026-02-01",
            summary="",
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _run_cli(tmp_path: Path, *extra: str) -> SimpleNamespace:
    """Run rss_reader.main() with extra args; capture output and mocks."""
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
        rss_reader.main()
    return SimpleNamespace(
        stdout=stdout.getvalue(),
        stderr=stderr.getvalue(),
        output_dir=output_dir,
        fetch=mock_fetch,
        track=mock_track,
        dashboard=mock_dashboard,
        alerts=mock_alerts,
        digest=mock_digest,
    )


def test_search_matches_story_titles(tmp_path) -> None:
    """Matching stories print status, counts, dates, and slug."""
    _seed_database(tmp_path / "output")
    result = _run_cli(tmp_path, "--search", "climate")
    out = result.stdout
    assert "Stories:" in out
    assert "[ACTIVE]" in out
    assert "Climate Summit Reaches Deal" in out
    assert "(1 sources, 2026-01-01 .. 2026-01-03, climate-summit)" in out
    assert "Election Night Results" not in out
    result.fetch.assert_not_called()
    result.track.assert_not_called()
    result.dashboard.assert_not_called()
    result.alerts.assert_not_called()
    result.digest.assert_not_called()


def test_search_matches_headline_titles(tmp_path) -> None:
    """Matching headlines print date, source, and title."""
    _seed_database(tmp_path / "output")
    result = _run_cli(tmp_path, "--search", "close races")
    out = result.stdout
    assert "Headlines:" in out
    assert (
        "2026-02-01  Wire Service  Election Night: Close Races Across the Country"
        in out
    )
    assert "Stories:" not in out


def test_search_matches_headline_summaries(tmp_path) -> None:
    """Headline summaries are matched as well as titles."""
    _seed_database(tmp_path / "output")
    result = _run_cli(tmp_path, "--search", "emissions")
    out = result.stdout
    assert "Headlines:" in out
    assert "2026-01-02  Left Outlet  Climate Summit Reaches Historic Deal" in out
    assert "Stories:" not in out


def test_search_is_case_insensitive(tmp_path) -> None:
    """Queries match regardless of case in stories and headlines."""
    _seed_database(tmp_path / "output")
    upper = _run_cli(tmp_path, "--search", "CLIMATE").stdout
    lower = _run_cli(tmp_path, "--search", "climate").stdout
    mixed = _run_cli(tmp_path, "--search", "ClImAtE").stdout
    assert upper == lower == mixed
    assert "Climate Summit Reaches Deal" in upper


def test_search_escapes_like_wildcards(tmp_path) -> None:
    """Percent and underscore in the query are matched literally."""
    output_dir = tmp_path / "output"
    _seed_database(output_dir)
    conn = db.connect(output_dir / "memory_whole.db")
    try:
        db.upsert_headline(
            conn,
            url="https://shop.example/50",
            title="50% Off Sale Starts Today",
            source="Shop Outlet",
            published_at="2026-03-01",
            first_seen="2026-03-01",
            last_seen="2026-03-01",
        )
        db.upsert_headline(
            conn,
            url="https://shop.example/save50",
            title="Save 50 On Groceries",
            source="Shop Outlet",
            published_at="2026-03-02",
            first_seen="2026-03-02",
            last_seen="2026-03-02",
        )
        db.upsert_headline(
            conn,
            url="https://pet.example/nap",
            title="Cat_Nap Special Discount",
            source="Pet Outlet",
            published_at="2026-03-03",
            first_seen="2026-03-03",
            last_seen="2026-03-03",
        )
        db.upsert_headline(
            conn,
            url="https://pet.example/catnap",
            title="CatNap Special Discount",
            source="Pet Outlet",
            published_at="2026-03-04",
            first_seen="2026-03-04",
            last_seen="2026-03-04",
        )
        conn.commit()
    finally:
        conn.close()

    pct = _run_cli(tmp_path, "--search", "50%").stdout
    assert "50% Off Sale Starts Today" in pct
    assert "Save 50 On Groceries" not in pct

    underscore = _run_cli(tmp_path, "--search", "Cat_Nap").stdout
    assert "Cat_Nap Special Discount" in underscore
    assert "CatNap Special Discount" not in underscore


def test_search_limit_caps_results(tmp_path) -> None:
    """--limit caps the number of stories and headlines per section."""
    output_dir = tmp_path / "output"
    _seed_database(output_dir)
    conn = db.connect(output_dir / "memory_whole.db")
    try:
        for i, day in enumerate(("2026-04-03", "2026-04-02", "2026-04-01"), 1):
            db.create_story(
                conn,
                slug=f"market-rally-{i}",
                title=f"Market Rally Story {i}",
                first_seen=day,
                last_seen=day,
            )
            db.upsert_headline(
                conn,
                url=f"https://markets.example/{i}",
                title=f"Market Rally Headline {i}",
                source="Markets Daily",
                published_at=day,
                first_seen=day,
                last_seen=day,
            )
        conn.commit()
    finally:
        conn.close()

    out = _run_cli(tmp_path, "--search", "market", "--limit", "2").stdout
    # Newest first (2026-04-03, 2026-04-02); the oldest is cut by --limit.
    assert out.count("market-rally-") == 2
    assert "market-rally-1" in out
    assert "market-rally-2" in out
    assert "market-rally-3" not in out
    assert "Market Rally Headline 1" in out
    assert "Market Rally Headline 2" in out
    assert "Market Rally Headline 3" not in out


def test_search_default_limit_is_20() -> None:
    """--limit defaults to 20 and --search stores the query string."""
    with patch.object(sys, "argv", ["rss_reader.py", "--search", "x"]):
        args = rss_reader.parse_args()
    assert args.search == "x"
    assert args.limit == 20


def test_search_no_matches_prints_message(tmp_path) -> None:
    """A query with no matches prints the standard no-match message."""
    _seed_database(tmp_path / "output")
    result = _run_cli(tmp_path, "--search", "zzz-nonexistent-topic")
    assert result.stdout.strip() == "No matches for: zzz-nonexistent-topic"


def test_search_excludes_artifact_pseudo_sources(tmp_path) -> None:
    """Headlines from legacy digest pseudo-sources never appear in results."""
    output_dir = tmp_path / "output"
    _seed_database(output_dir)
    conn = db.connect(output_dir / "memory_whole.db")
    try:
        db.upsert_headline(
            conn,
            url="https://legacy.example/digest",
            title="Legacy Digest Headline About Penguins",
            source="Daily RSS Digest - 2026-01-01",
            published_at="2026-01-01",
            first_seen="2026-01-01",
            last_seen="2026-01-01",
        )
        conn.commit()
    finally:
        conn.close()

    result = _run_cli(tmp_path, "--search", "penguins")
    assert result.stdout.strip() == "No matches for: penguins"


def test_search_does_not_modify_database(tmp_path) -> None:
    """Searching leaves story/headline counts unchanged."""
    db_path = _seed_database(tmp_path / "output")
    conn = db.connect(db_path)
    before = (db.headline_count(conn), db.story_count(conn))
    conn.close()

    _run_cli(tmp_path, "--search", "climate")

    conn = db.connect(db_path)
    try:
        after = (db.headline_count(conn), db.story_count(conn))
    finally:
        conn.close()
    assert before == after


def test_search_missing_database_exits_one(tmp_path) -> None:
    """A missing database prints a clear error, exits 1, and creates nothing."""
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
        "--search",
        "climate",
    ]
    with (
        patch.object(sys, "argv", argv),
        patch("rss_reader.fetcher.fetch_all_feeds") as mock_fetch,
        redirect_stdout(stdout),
        redirect_stderr(stderr),
        pytest.raises(SystemExit) as ctx,
    ):
        rss_reader.main()
    assert ctx.value.code == 1
    assert "not found" in (stdout.getvalue() + stderr.getvalue()).lower()
    mock_fetch.assert_not_called()
    assert not (output_dir / "memory_whole.db").exists()


@pytest.mark.parametrize(
    ("bad_value", "expected"),
    [
        ("0", "positive integer"),
        ("-3", "positive integer"),
        ("abc", "invalid integer"),
    ],
)
def test_search_rejects_invalid_limit(tmp_path, bad_value: str, expected: str) -> None:
    """Non-positive or non-integer --limit values fail with an argparse error."""
    _seed_database(tmp_path / "output")
    config_path = _write_config(tmp_path)
    stderr = io.StringIO()
    argv = [
        "rss_reader.py",
        "--config",
        str(config_path),
        "--output-dir",
        str(tmp_path / "output"),
        "--search",
        "climate",
        "--limit",
        bad_value,
    ]
    with (
        patch.object(sys, "argv", argv),
        redirect_stderr(stderr),
        pytest.raises(SystemExit) as ctx,
    ):
        rss_reader.main()
    assert ctx.value.code == 2
    assert expected in stderr.getvalue()
