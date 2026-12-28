"""Deterministic offline pytest tests for digest.py edge cases (issue #117).

Covers:
- Empty digests (empty database, nothing-significant state, file and ntfy output)
- Unicode titles (verbatim preservation, codepoint truncation, MIME round-trip)
- Very long summaries and titles (storage, section truncation, ntfy size limit)
- Missing fields (config sections, delivery channels, empty story titles)

All network-facing calls are replaced with fakes or monkeypatched stubs and
the clock is frozen, so dates, filenames, and output are deterministic.
No live feeds, SMTP servers, or ntfy endpoints are touched.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from email import message_from_string
from email.header import decode_header, make_header
from unittest.mock import MagicMock

import pytest

import db
import digest
import silence

FROZEN_NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc)
FROZEN_DATE = "2026-12-27"


class _FrozenDatetime(datetime):
    """``datetime`` stand-in pinned to a fixed instant."""

    @classmethod
    def now(cls, tz: timezone | None = None) -> datetime:
        if tz is None:
            return FROZEN_NOW.replace(tzinfo=None)
        return FROZEN_NOW


@pytest.fixture()
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> str:
    """Pin ``datetime.now`` in digest and silence so dates are deterministic."""
    monkeypatch.setattr(digest, "datetime", _FrozenDatetime)
    monkeypatch.setattr(silence, "datetime", _FrozenDatetime)
    return FROZEN_DATE


def _add_story(
    conn: sqlite3.Connection,
    *,
    slug: str,
    title: str,
    sources: list[str],
    status: str = "active",
    importance: float = 5.0,
    peak: int = 1,
    day: str = FROZEN_DATE,
    summary: str = "",
) -> int:
    """Create a story with one headline per source and return its id."""
    sid = db.create_story(conn, slug=slug, title=title, first_seen=day, last_seen=day)
    for i, source in enumerate(sources):
        url = f"https://example.com/{slug}/{i}"
        db.upsert_headline(
            conn,
            url=url,
            title=title,
            source=source,
            published_at=day,
            first_seen=day,
            last_seen=day,
            summary=summary,
        )
        conn.execute("UPDATE headlines SET story_id = ? WHERE url = ?", (sid, url))
    conn.execute(
        "UPDATE stories SET status = ?, importance_score = ?,"
        " peak_source_count = ? WHERE id = ?",
        (status, importance, peak, sid),
    )
    conn.commit()
    return sid


# ---------------------------------------------------------------------------
# Empty digests
# ---------------------------------------------------------------------------


class TestEmptyDigests:
    def test_empty_database_builds_minimal_wellformed_digest(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        text = digest._build_digest_text(conn, {})

        lines = text.splitlines()
        assert lines[0] == f"=== Memory Whole Daily Digest — {FROZEN_DATE} ==="
        assert lines[-1] == "— Memory Whole"
        assert "Headlines: 0  |  Stories: 0" in text
        assert "No significant activity to report." in text
        assert "TOP STORIES" not in text
        assert "DISAPPEARED" not in text
        assert "SILENCE GAPS" not in text

    def test_stories_present_but_nothing_significant_stays_minimal(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        # A 'gone' story with a single peak source is below the digest's
        # hard-coded min_peak_sources=2 threshold, so no section appears.
        _add_story(
            conn,
            slug="lonely-gone",
            title="Once Big Now Gone",
            sources=["CNN Top Stories"],
            status="gone",
            importance=3.0,
            peak=1,
        )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        assert "Headlines: 1  |  Stories: 1" in text
        assert "No significant activity to report." in text
        assert "TOP STORIES" not in text
        assert "DISAPPEARED" not in text
        assert "SILENCE GAPS" not in text

    def test_empty_digest_file_matches_built_text(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
    ) -> None:
        config: dict = {"digest": {"enabled": True}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        files = sorted(tmp_path.glob("digest-*.txt"))
        assert [f.name for f in files] == [f"digest-{FROZEN_DATE}.txt"]
        content = files[0].read_text(encoding="utf-8")
        assert content == digest._build_digest_text(conn, config)
        assert "No significant activity to report." in content

    def test_empty_digest_ntfy_receives_full_untruncated_text(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[tuple] = []
        monkeypatch.setattr(
            digest, "send_ntfy", lambda *a, **k: calls.append((a, k)) or True
        )
        config = {"digest": {"enabled": True, "ntfy_topic": "mw-edge-topic"}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        assert len(calls) == 1
        args, kwargs = calls[0]
        assert args[0] == "mw-edge-topic"
        assert args[1] == f"Memory Whole Digest — {FROZEN_DATE}"
        assert "No significant activity to report." in args[2]
        assert "[truncated]" not in args[2]
        assert kwargs == {"priority": "default"}


# ---------------------------------------------------------------------------
# Unicode titles
# ---------------------------------------------------------------------------

UNICODE_TITLE = "全球气温创纪录 🔥 — Café à la Ünicode"


class TestUnicodeTitles:
    def test_unicode_title_is_preserved_verbatim(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        _add_story(
            conn,
            slug="unicode",
            title=UNICODE_TITLE,
            sources=["CNN Top Stories"],
        )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        assert UNICODE_TITLE in text
        assert "全球气温创纪录" in text
        assert "🔥" in text

    def test_unicode_title_truncated_to_eighty_codepoints(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        title = "漢字" * 100  # 200 codepoints, every one multibyte
        _add_story(conn, slug="cjk", title=title, sources=["NPR News"])

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        # Truncation counts codepoints, never splitting a multibyte character.
        assert f"  1. [ACTIVE] {title[:80]} (1 source)" in text
        assert title not in text
        assert "漢字" * 41 not in text  # 82 codepoints would exceed the cut

    def test_unicode_digest_file_roundtrips_as_utf8(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
    ) -> None:
        _add_story(
            conn,
            slug="unicode-file",
            title=UNICODE_TITLE,
            sources=["CNN Top Stories", "MSNBC Top Stories"],
        )
        config: dict = {"digest": {"enabled": True}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        content = (tmp_path / f"digest-{FROZEN_DATE}.txt").read_text(encoding="utf-8")
        assert UNICODE_TITLE in content
        assert content == digest._build_digest_text(conn, config)

    def test_unicode_silence_gap_title_truncated_to_seventy_codepoints(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        title = "語" * 150
        _add_story(
            conn,
            slug="unicode-silence",
            title=title,
            sources=["MSNBC Top Stories", "The Intercept", "HuffPost"],
        )
        config = {
            "silence": {
                "enabled": True,
                "min_sources_covering": 2,
                "lookback_days": 30,
            }
        }

        text = digest._build_digest_text(conn, config)

        assert f"RIGHT SILENT: {title[:70]} (covered by " in text
        assert title not in text
        assert "語" * 81 not in text
        for source in ("MSNBC Top Stories", "The Intercept", "HuffPost"):
            assert source in text

    def test_unicode_email_body_and_subject_survive_mime_roundtrip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = MagicMock()
        smtp_calls: list = []

        class FakeSMTP:
            def __init__(self, host: str, port: int, timeout: int = 0):
                smtp_calls.append((host, port, timeout))
                self._server = server

            def __enter__(self):
                return self._server

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr("digest.smtplib.SMTP", FakeSMTP)
        body = "Digest body with éè, 漢字, and 🔥 emoji."
        subject = f"Memory Whole Digest — {FROZEN_DATE}"

        assert (
            digest._send_email(
                subject=subject,
                body=body,
                smtp_host="smtp.example.com",
                smtp_port=587,
                smtp_user="user",
                smtp_pass="password",
                smtp_from="from@example.com",
                smtp_to="to@example.com",
            )
            is True
        )

        assert smtp_calls == [("smtp.example.com", 587, 15)]
        server.starttls.assert_called_once_with()
        server.sendmail.assert_called_once()
        payload = server.sendmail.call_args.args[2]
        parsed = message_from_string(payload)
        assert str(make_header(decode_header(parsed["Subject"]))) == subject
        part = parsed.get_payload()[0]
        assert part.get_payload(decode=True).decode("utf-8") == body


# ---------------------------------------------------------------------------
# Very long summaries and titles
# ---------------------------------------------------------------------------


class TestVeryLongContent:
    def test_very_long_headline_summary_is_stored_but_never_digested(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        summary = "x" * 200_000
        _add_story(
            conn,
            slug="huge-summary",
            title="Story With A Massive Summary",
            sources=["CNN Top Stories", "FOX News Latest", "NPR News"],
            summary=summary,
        )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        assert db.headline_count(conn) == 3
        row = conn.execute(
            "SELECT summary FROM headlines WHERE story_id ="
            " (SELECT id FROM stories WHERE slug = 'huge-summary') LIMIT 1"
        ).fetchone()
        assert row["summary"] == summary
        # The digest lists the story but never pulls summaries into the text.
        assert "Story With A Massive Summary" in text
        assert "x" * 50 not in text
        assert len(text) < 2_000

    def test_very_long_titles_are_truncated_in_top_and_disappeared_sections(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        active_title = "A" * 5_000
        gone_title = "B" * 5_000
        _add_story(
            conn,
            slug="long-active",
            title=active_title,
            sources=["CNN Top Stories", "MSNBC Top Stories"],
            importance=10.0,
        )
        _add_story(
            conn,
            slug="long-gone",
            title=gone_title,
            sources=["NPR News"],
            status="gone",
            importance=8.0,
            peak=3,
            day="2026-12-20",
        )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        assert f"  1. [ACTIVE] {'A' * 80} (2 sources)" in text
        assert f"  • {'B' * 80} (peak 3 sources, last seen 2026-12-20)" in text
        assert active_title not in text
        assert gone_title not in text
        assert "A" * 81 not in text
        assert "B" * 81 not in text

    def test_oversized_digest_is_full_in_file_and_email_but_truncated_for_ntfy(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        huge = "L" * 50_000
        monkeypatch.setattr(digest, "_build_digest_text", lambda *_a, **_k: huge)
        ntfy_calls: list = []
        monkeypatch.setattr(
            digest, "send_ntfy", lambda *a, **k: ntfy_calls.append((a, k)) or True
        )
        email_calls: list = []
        monkeypatch.setattr(
            digest, "_send_email", lambda **kw: email_calls.append(kw) or True
        )
        config = {
            "digest": {
                "enabled": True,
                "ntfy_topic": "mw-edge-topic",
                "smtp_host": "smtp.example.com",
            }
        }

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        # The file keeps the full digest.
        content = (tmp_path / f"digest-{FROZEN_DATE}.txt").read_text(encoding="utf-8")
        assert content == huge

        # The email body is untruncated.
        assert len(email_calls) == 1
        assert email_calls[0]["body"] == huge

        # ntfy respects its size limit.
        assert len(ntfy_calls) == 1
        body = ntfy_calls[0][0][2]
        assert body == "L" * 3900 + "\n[truncated]"
        assert len(body) == 3912

    def test_top_stories_section_is_capped_at_ten(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        for i in range(1, 13):
            _add_story(
                conn,
                slug=f"story-{i:02d}",
                title=f"Story {i:02d} Title",
                sources=["CNN Top Stories"],
                importance=float(i),
            )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        top_lines = [
            line for line in text.splitlines() if re.match(r"^  \d+\. \[", line)
        ]
        assert len(top_lines) == 10
        assert "Story 12 Title" in text
        # The two lowest-importance stories drop off the list.
        assert "Story 01 Title" not in text
        assert "Story 02 Title" not in text

    def test_disappeared_section_is_capped_at_ten(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        for i in range(1, 13):
            _add_story(
                conn,
                slug=f"gone-{i:02d}",
                title=f"Gone Story {i:02d}",
                sources=["CNN Top Stories"],
                status="gone",
                importance=float(i),
                peak=2,
            )

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        bullet_lines = [line for line in text.splitlines() if line.startswith("  • ")]
        assert len(bullet_lines) == 10
        assert "Gone Story 12" in text
        assert "Gone Story 01" not in text
        assert "Gone Story 02" not in text


# ---------------------------------------------------------------------------
# Missing fields
# ---------------------------------------------------------------------------


class TestMissingFields:
    def test_missing_silence_section_uses_default_parameters(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list = []
        monkeypatch.setattr(
            digest, "detect_silence", lambda _conn, **kw: calls.append(kw) or []
        )

        digest._build_digest_text(conn, {})

        assert calls == [{"min_sources_covering": 2, "lookback_days": 7}]

    def test_silence_section_without_subfields_uses_defaults(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list = []
        monkeypatch.setattr(
            digest, "detect_silence", lambda _conn, **kw: calls.append(kw) or []
        )

        digest._build_digest_text(conn, {"silence": {"enabled": True}})
        assert calls == [{"min_sources_covering": 2, "lookback_days": 7}]

        digest._build_digest_text(
            conn, {"silence": {"enabled": True, "min_sources_covering": 3}}
        )
        assert calls[-1] == {"min_sources_covering": 3, "lookback_days": 7}

    def test_missing_enabled_key_disables_digest(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
    ) -> None:
        # A digest section without "enabled" falls back to disabled.
        config = {"digest": {"ntfy_topic": "mw-edge-topic"}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is False
        assert list(tmp_path.glob("digest-*.txt")) == []

    def test_enabled_digest_without_channels_writes_file_only(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _fail(*args, **kwargs):
            raise AssertionError("no network channel should be used")

        monkeypatch.setattr(digest, "send_ntfy", _fail)
        monkeypatch.setattr(digest, "_send_email", _fail)

        result = digest.run_digest(
            conn, {"digest": {"enabled": True}}, output_dir=str(tmp_path)
        )

        assert result is True
        assert len(list(tmp_path.glob("digest-*.txt"))) == 1

    def test_blank_ntfy_topic_is_treated_as_missing(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list = []
        monkeypatch.setattr(digest, "send_ntfy", lambda *a, **k: calls.append(a))
        config = {"digest": {"enabled": True, "ntfy_topic": "   "}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        assert calls == []
        assert len(list(tmp_path.glob("digest-*.txt"))) == 1

    def test_missing_output_dir_skips_file_but_still_delivers(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list = []
        monkeypatch.setattr(
            digest, "send_ntfy", lambda *a, **k: calls.append(a) or True
        )
        config = {"digest": {"enabled": True, "ntfy_topic": "mw-edge-topic"}}

        assert digest.run_digest(conn, config, output_dir=None) is True

        assert len(calls) == 1
        assert calls[0][0] == "mw-edge-topic"

    def test_missing_smtp_subfields_skip_connection(
        self,
        conn: sqlite3.Connection,
        frozen_clock: str,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # smtp_host is set but every other field is missing: the email
        # short-circuits without ever contacting an SMTP server.
        def _no_smtp(*args, **kwargs):
            raise AssertionError("SMTP must not be contacted")

        monkeypatch.setattr("digest.smtplib.SMTP", _no_smtp)
        config = {"digest": {"enabled": True, "smtp_host": "smtp.example.com"}}

        assert digest.run_digest(conn, config, output_dir=str(tmp_path)) is True

        assert len(list(tmp_path.glob("digest-*.txt"))) == 1

    def test_story_with_empty_title_is_still_listed(
        self, conn: sqlite3.Connection, frozen_clock: str
    ) -> None:
        _add_story(conn, slug="blank", title="", sources=["CNN Top Stories"])

        text = digest._build_digest_text(conn, {"silence": {"enabled": False}})

        assert "  1. [ACTIVE]  (1 source)" in text
        assert "No significant activity" not in text
