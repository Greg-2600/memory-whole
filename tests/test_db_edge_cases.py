"""Edge-case coverage for the database query and write helpers."""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

import db


@pytest.fixture()
def temp_conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """File-backed SQLite database with schema initialized."""
    conn = db.connect(tmp_path / "edge-cases.sqlite")
    db.init_db(conn)
    yield conn
    conn.close()


def test_empty_database_queries_and_snapshot_maintenance(
    temp_conn: sqlite3.Connection,
) -> None:
    assert db.headline_count(temp_conn) == 0
    assert db.story_count(temp_conn) == 0
    assert db.get_recent_headlines(temp_conn) == []
    assert db.get_top_stories(temp_conn) == []
    assert db.get_disappeared_stories(temp_conn) == []
    assert db.get_all_stories(temp_conn) == []
    assert db.get_story_snapshots(temp_conn, 1) == []
    assert db.get_source_story_matrix(temp_conn) == []
    assert db.get_story_headlines(temp_conn, 1) == []
    assert list(db.iter_story_headlines(temp_conn, 1)) == []
    assert db.get_story_source_names(temp_conn, 1) == []

    db.update_daily_snapshots(temp_conn, today="2026-03-27")
    db.update_statuses(temp_conn, today="2026-03-27")
    assert db.backfill_daily_snapshots(temp_conn) == 0
    assert temp_conn.execute("SELECT COUNT(*) FROM daily_snapshots").fetchone()[0] == 0


def test_missing_headline_and_story_ids_are_safe(
    temp_conn: sqlite3.Connection,
) -> None:
    assert db.get_story_for_headline(temp_conn, 404) is None
    assert db.get_story_snapshots(temp_conn, 404) == []
    assert db.get_story_source_names(temp_conn, 404) == []

    db.assign_headline_to_story(temp_conn, 404, 505)
    db.refresh_story(temp_conn, 505)

    assert db.headline_count(temp_conn) == 0
    assert db.story_count(temp_conn) == 0


def test_zero_day_and_zero_limit_boundaries(temp_conn: sqlite3.Connection) -> None:
    for i, last_seen in enumerate(["2026-03-26", "2026-03-27", "2026-03-27"]):
        db.upsert_headline(
            temp_conn,
            url=f"https://example.com/{i}",
            title=f"Headline {i}",
            source="Source A",
            published_at=last_seen,
            first_seen=last_seen,
            last_seen=last_seen,
            summary="summary",
        )

    zero_day = db.get_recent_headlines(temp_conn, days=0, max_summary_chars=0)
    assert len(zero_day) == 2
    assert {row["last_seen"] for row in zero_day} == {"2026-03-27"}
    assert {row["summary"] for row in zero_day} == {""}
    assert len(db.get_recent_headlines(temp_conn, days=1)) == 3

    first_id = db.create_story(
        temp_conn,
        slug="first",
        title="First",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    second_id = db.create_story(
        temp_conn,
        slug="second",
        title="Second",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    temp_conn.execute(
        "UPDATE stories SET importance_score = 2 WHERE id = ?", (first_id,)
    )
    temp_conn.execute(
        "UPDATE stories SET importance_score = 1 WHERE id = ?", (second_id,)
    )

    assert db.get_top_stories(temp_conn, limit=0) == []
    assert [row["id"] for row in db.get_top_stories(temp_conn, limit=1)] == [first_id]


def test_repeated_headline_upsert_is_idempotent(
    temp_conn: sqlite3.Connection,
) -> None:
    headline = {
        "url": "https://example.com/repeated",
        "title": "Same title",
        "source": "Source A",
        "published_at": "2026-03-27",
        "first_seen": "2026-03-27",
        "last_seen": "2026-03-27",
        "summary": "Same summary",
    }
    db.upsert_headline(temp_conn, **headline)
    db.upsert_headline(temp_conn, **headline)

    row = temp_conn.execute("SELECT * FROM headlines").fetchone()
    assert db.headline_count(temp_conn) == 1
    assert row["url"] == headline["url"]
    assert row["title"] == headline["title"]
    assert row["source"] == headline["source"]
    assert row["first_seen"] == headline["first_seen"]
    assert row["last_seen"] == headline["last_seen"]
    assert row["summary"] == headline["summary"]


def test_repeated_daily_snapshot_update_does_not_duplicate_rows(
    temp_conn: sqlite3.Connection,
) -> None:
    story_id = db.create_story(
        temp_conn,
        slug="snapshot",
        title="Snapshot",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    db.upsert_headline(
        temp_conn,
        url="https://example.com/snapshot",
        title="Snapshot headline",
        source="Source A",
        published_at="2026-03-27",
        first_seen="2026-03-27",
        last_seen="2026-03-27",
    )
    headline_id = temp_conn.execute(
        "SELECT id FROM headlines WHERE url = ?", ("https://example.com/snapshot",)
    ).fetchone()["id"]
    db.assign_headline_to_story(temp_conn, headline_id, story_id)

    db.update_daily_snapshots(temp_conn, today="2026-03-27")
    db.update_daily_snapshots(temp_conn, today="2026-03-27")

    rows = temp_conn.execute(
        "SELECT date, source_count, headline_count FROM daily_snapshots"
    ).fetchall()
    assert len(rows) == 1
    assert (rows[0]["date"], rows[0]["source_count"], rows[0]["headline_count"]) == (
        "2026-03-27",
        1,
        1,
    )
