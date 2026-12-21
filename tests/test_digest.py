"""Tests for daily digest generation."""

import logging
import smtplib
import sqlite3
from email import message_from_string
from unittest.mock import MagicMock, patch

import pytest

import db
from alerts import init_alert_tables
from digest import _build_digest_text, _send_email, run_digest


def _setup_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    init_alert_tables(conn)
    return conn


def _populate_stories(conn):
    """Add a few stories for digest testing."""
    sid1 = db.create_story(
        conn,
        slug="active-story",
        title="Active Story About Politics",
        first_seen="2025-01-14",
        last_seen="2025-01-15",
    )
    conn.execute(
        "UPDATE stories SET status = 'active', importance_score = 10.0, peak_source_count = 4 WHERE id = ?",
        (sid1,),
    )

    # Add some headlines for source counting
    for i, source in enumerate(["CNN Top Stories", "FOX News Latest", "NPR News"]):
        db.upsert_headline(
            conn,
            url=f"http://example.com/{i}",
            title=f"Active Story Headline {i}",
            source=source,
            published_at="2025-01-15",
            first_seen="2025-01-15",
            last_seen="2025-01-15",
        )
        conn.execute(
            "UPDATE headlines SET story_id = ? WHERE url = ?",
            (sid1, f"http://example.com/{i}"),
        )

    sid2 = db.create_story(
        conn,
        slug="gone-story",
        title="Disappeared Story Nobody Talks About",
        first_seen="2025-01-01",
        last_seen="2025-01-05",
    )
    conn.execute(
        "UPDATE stories SET status = 'gone', importance_score = 8.0, peak_source_count = 5 WHERE id = ?",
        (sid2,),
    )
    conn.commit()
    return sid1, sid2


class TestBuildDigestText:
    def test_empty_db(self):
        conn = _setup_db()
        text = _build_digest_text(conn, {})
        assert "Memory Whole" in text
        assert "Digest" in text

    def test_includes_top_stories(self):
        conn = _setup_db()
        _populate_stories(conn)
        text = _build_digest_text(conn, {})
        assert "Active Story" in text
        assert "TOP STORIES" in text

    def test_includes_disappeared(self):
        conn = _setup_db()
        _populate_stories(conn)
        text = _build_digest_text(conn, {})
        assert "DISAPPEARED" in text
        assert "Disappeared Story" in text

    def test_includes_silence_gaps(self):
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        conn = _setup_db()
        sid = db.create_story(
            conn,
            slug="left-only-digest",
            title="Left Only Digest Story",
            first_seen=today,
            last_seen=today,
        )
        conn.execute(
            "UPDATE stories SET status = 'active', importance_score = 5.0 WHERE id = ?",
            (sid,),
        )
        # Only left sources
        for i, source in enumerate(
            ["CNN Top Stories", "MSNBC Top Stories", "NPR News"]
        ):
            db.upsert_headline(
                conn,
                url=f"http://silence-test.com/{i}",
                title=f"Silence headline {i}",
                source=source,
                published_at=today,
                first_seen=today,
                last_seen=today,
            )
            conn.execute(
                "UPDATE headlines SET story_id = ? WHERE url = ?",
                (sid, f"http://silence-test.com/{i}"),
            )
        conn.commit()

        config = {
            "silence": {"enabled": True, "min_sources_covering": 2, "lookback_days": 30}
        }
        text = _build_digest_text(conn, config)
        assert "SILENCE" in text


class TestRunDigest:
    def test_disabled_returns_false(self):
        conn = _setup_db()
        result = run_digest(conn, {"digest": {"enabled": False}})
        assert result is False

    def test_no_config_returns_false(self):
        conn = _setup_db()
        result = run_digest(conn, {})
        assert result is False

    def test_writes_to_file(self, tmp_path):
        conn = _setup_db()
        _populate_stories(conn)
        config = {"digest": {"enabled": True}}
        result = run_digest(conn, config, output_dir=str(tmp_path))
        assert result is True

        # Check that a digest file was written
        files = list(tmp_path.glob("digest-*.txt"))
        assert len(files) == 1
        content = files[0].read_text()
        assert "Memory Whole" in content

    @patch("digest.send_ntfy", return_value=True)
    def test_sends_ntfy(self, mock_ntfy, tmp_path):
        conn = _setup_db()
        _populate_stories(conn)
        config = {
            "digest": {
                "enabled": True,
                "ntfy_topic": "test-digest",
            }
        }
        run_digest(conn, config, output_dir=str(tmp_path))
        mock_ntfy.assert_called_once()
        # Check topic was passed
        assert mock_ntfy.call_args[0][0] == "test-digest"

    @patch("alerts.urllib.request.urlopen")
    def test_unsafe_ntfy_topic_is_not_sent(self, mock_urlopen, tmp_path):
        conn = _setup_db()
        _populate_stories(conn)
        config = {
            "digest": {
                "enabled": True,
                "ntfy_topic": "../escape",
            }
        }
        assert run_digest(conn, config, output_dir=str(tmp_path)) is True
        mock_urlopen.assert_not_called()

    def test_digest_config_validation_rejects_bad_smtp_port_and_topic(self):
        import fetcher

        for digest_cfg, key in (
            ({"smtp_port": 0}, "digest.smtp_port"),
            ({"smtp_port": 65536}, "digest.smtp_port"),
            ({"ntfy_topic": "https://evil.example/topic"}, "digest.ntfy_topic"),
            ({"ntfy_topic": "bad topic"}, "digest.ntfy_topic"),
            ({"smtp_host": "smtp.example.com\nX: 1"}, "digest.smtp_host"),
            ({"smtp_from": "not-an-email"}, "digest.smtp_from"),
            ({"smtp_to": "to@example.com\r\nBcc: x@example.com"}, "digest.smtp_to"),
        ):
            results = fetcher.validate_feeds(
                {
                    "feeds": [
                        {"name": "Feed", "url": "https://example.com/rss"},
                    ],
                    "digest": digest_cfg,
                }
            )
            errors = [e for r in results for e in r.errors]
            assert any(key in e for e in errors), errors

    @patch("digest._send_email", return_value=True)
    def test_calls_send_email_when_smtp_configured(self, mock_send_email, tmp_path):
        conn = _setup_db()
        _populate_stories(conn)
        config = {
            "digest": {
                "enabled": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 2525,
                "smtp_user": "user",
                "smtp_pass": "password",
                "smtp_from": "from@example.com",
                "smtp_to": "to@example.com",
            }
        }
        assert run_digest(conn, config, output_dir=str(tmp_path)) is True
        mock_send_email.assert_called_once()
        kwargs = mock_send_email.call_args.kwargs
        assert kwargs["smtp_host"] == "smtp.example.com"
        assert kwargs["smtp_port"] == 2525
        assert kwargs["smtp_user"] == "user"
        assert kwargs["smtp_pass"] == "password"
        assert kwargs["smtp_from"] == "from@example.com"
        assert kwargs["smtp_to"] == "to@example.com"
        assert "Memory Whole Digest" in kwargs["subject"]
        assert "Memory Whole" in kwargs["body"]

    @patch("digest._send_email")
    @patch("digest.smtplib.SMTP")
    def test_disabled_smtp_config_skips_email(
        self, mock_smtp, mock_send_email, tmp_path
    ):
        conn = _setup_db()
        _populate_stories(conn)
        config = {
            "digest": {
                "enabled": True,
                "smtp_host": "",
                "smtp_user": "user",
                "smtp_pass": "password",
                "smtp_from": "from@example.com",
                "smtp_to": "to@example.com",
            }
        }
        assert run_digest(conn, config, output_dir=str(tmp_path)) is True
        mock_send_email.assert_not_called()
        mock_smtp.assert_not_called()

    @patch("digest.smtplib.SMTP")
    def test_malformed_smtp_header_does_not_abort_digest(
        self, mock_smtp, tmp_path, caplog
    ):
        conn = _setup_db()
        _populate_stories(conn)
        config = {
            "digest": {
                "enabled": True,
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "smtp_user": "user",
                "smtp_pass": "password",
                "smtp_from": "from@example.com\r\nBcc: evil@example.com",
                "smtp_to": "to@example.com",
            }
        }
        with caplog.at_level(logging.WARNING):
            assert run_digest(conn, config, output_dir=str(tmp_path)) is True
        mock_smtp.assert_not_called()
        assert "Email send failed" in caplog.text
        assert len(list(tmp_path.glob("digest-*.txt"))) == 1


class TestSendEmail:
    @patch("digest.smtplib.SMTP")
    def test_success_uses_starttls_login_and_sendmail(self, mock_smtp):
        server = MagicMock()
        mock_smtp.return_value.__enter__.return_value = server

        result = _send_email(
            subject="Test Subject",
            body="Test body",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="user",
            smtp_pass="password",
            smtp_from="from@example.com",
            smtp_to="to@example.com",
        )

        assert result is True
        mock_smtp.assert_called_once_with("smtp.example.com", 587, timeout=15)
        server.starttls.assert_called_once_with()
        server.login.assert_called_once_with("user", "password")
        server.sendmail.assert_called_once()
        args = server.sendmail.call_args.args
        assert args[0] == "from@example.com"
        assert args[1] == ["to@example.com"]
        message = args[2]
        assert "From: from@example.com" in message
        assert "To: to@example.com" in message
        assert "Subject: Test Subject" in message
        parsed = message_from_string(message)
        body_part = parsed.get_payload()[0]
        assert body_part.get_payload(decode=True).decode("utf-8") == "Test body"
        mock_smtp.return_value.__exit__.assert_called_once()

    @pytest.mark.parametrize(
        "missing_field",
        [
            "smtp_host",
            "smtp_user",
            "smtp_pass",
            "smtp_from",
            "smtp_to",
        ],
    )
    @patch("digest.smtplib.SMTP")
    def test_missing_required_config_returns_false_without_connecting(
        self, mock_smtp, missing_field
    ):
        config = {
            "subject": "Test Subject",
            "body": "Test body",
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "user",
            "smtp_pass": "password",
            "smtp_from": "from@example.com",
            "smtp_to": "to@example.com",
        }
        config[missing_field] = ""

        assert _send_email(**config) is False
        mock_smtp.assert_not_called()

    @pytest.mark.parametrize(
        "error",
        [
            smtplib.SMTPException("smtp failure"),
            OSError("network failure"),
        ],
    )
    @patch("digest.smtplib.SMTP")
    def test_smtp_failure_returns_false(self, mock_smtp, error):
        mock_smtp.side_effect = error

        result = _send_email(
            subject="Test Subject",
            body="Test body",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="user",
            smtp_pass="password",
            smtp_from="from@example.com",
            smtp_to="to@example.com",
        )

        assert result is False
        mock_smtp.assert_called_once_with("smtp.example.com", 587, timeout=15)

    @patch("digest.smtplib.SMTP")
    def test_login_failure_returns_false(self, mock_smtp):
        server = MagicMock()
        server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"denied")
        mock_smtp.return_value.__enter__.return_value = server

        result = _send_email(
            subject="Test Subject",
            body="Test body",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_user="user",
            smtp_pass="wrong",
            smtp_from="from@example.com",
            smtp_to="to@example.com",
        )

        assert result is False
        server.login.assert_called_once_with("user", "wrong")
        server.sendmail.assert_not_called()

    @pytest.mark.parametrize(
        "field,value",
        [
            ("smtp_from", "from@example.com\r\nBcc: evil@example.com"),
            ("smtp_to", "to@example.com\nBcc: evil@example.com"),
            ("subject", "Digest\r\nBcc: evil@example.com"),
        ],
    )
    @patch("digest.smtplib.SMTP")
    def test_header_value_error_returns_false_and_warns(
        self, mock_smtp, field, value, caplog
    ):
        kwargs = {
            "subject": "Test Subject",
            "body": "Test body",
            "smtp_host": "smtp.example.com",
            "smtp_port": 587,
            "smtp_user": "user",
            "smtp_pass": "password",
            "smtp_from": "from@example.com",
            "smtp_to": "to@example.com",
        }
        kwargs[field] = value

        with caplog.at_level(logging.WARNING):
            assert _send_email(**kwargs) is False
        mock_smtp.assert_not_called()
        assert "Email send failed" in caplog.text

    @patch("digest.smtplib.SMTP")
    @patch(
        "digest.email.mime.multipart.MIMEMultipart",
        side_effect=ValueError("invalid header"),
    )
    def test_header_value_error_from_construction_returns_false(
        self, mock_message, mock_smtp, caplog
    ):
        with caplog.at_level(logging.WARNING):
            assert (
                _send_email(
                    subject="Test Subject",
                    body="Test body",
                    smtp_host="smtp.example.com",
                    smtp_port=587,
                    smtp_user="user",
                    smtp_pass="password",
                    smtp_from="from@example.com",
                    smtp_to="to@example.com",
                )
                is False
            )
        mock_message.assert_called_once_with()
        mock_smtp.assert_not_called()
        assert "Email send failed" in caplog.text


class TestDigestEdgeCases:
    def test_empty_db_reports_no_significant_activity(self):
        conn = _setup_db()

        text = _build_digest_text(conn, {})

        assert "Headlines: 0  |  Stories: 0" in text
        assert "No significant activity to report." in text
        assert "TOP STORIES" not in text
        assert "DISAPPEARED" not in text
        assert "SILENCE GAPS" not in text

    @pytest.mark.parametrize(
        "source_count,source_label",
        [(1, "1 source"), (2, "2 sources")],
    )
    def test_top_story_truncates_title_and_formats_source_count(
        self, source_count, source_label
    ):
        title = "T" * 81
        story = {
            "source_count": source_count,
            "status": "active",
            "representative_title": title,
        }
        with (
            patch("digest.db.headline_count", return_value=0),
            patch("digest.db.story_count", return_value=1),
            patch("digest.db.get_top_stories", return_value=[story]),
            patch("digest.db.get_disappeared_stories", return_value=[]),
        ):
            text = _build_digest_text(None, {"silence": {"enabled": False}})

        assert f"  1. [ACTIVE] {'T' * 80} ({source_label})" in text
        assert "T" * 81 not in text

    @patch("digest._send_email", return_value=False)
    @patch("digest._build_digest_text", return_value="digest text")
    def test_missing_smtp_fields_use_defaults(self, mock_build, mock_send_email):
        config = {"digest": {"enabled": True, "smtp_host": "smtp.example.com"}}

        assert run_digest(None, config) is True

        mock_build.assert_called_once_with(None, config)
        kwargs = mock_send_email.call_args.kwargs
        assert kwargs["smtp_port"] == 587
        assert kwargs["smtp_user"] == ""
        assert kwargs["smtp_pass"] == ""
        assert kwargs["smtp_from"] == ""
        assert kwargs["smtp_to"] == ""

    @pytest.mark.parametrize(
        "text_length,expected_length,truncated",
        [(3900, 3900, False), (3901, 3912, True)],
    )
    @patch("digest.send_ntfy")
    @patch("digest._build_digest_text")
    def test_ntfy_body_truncation_boundary(
        self, mock_build, mock_send_ntfy, text_length, expected_length, truncated
    ):
        mock_build.return_value = "x" * text_length
        config = {"digest": {"enabled": True, "ntfy_topic": "digest-topic"}}

        assert run_digest(None, config) is True

        body = mock_send_ntfy.call_args.args[2]
        assert len(body) == expected_length
        assert body.endswith("\n[truncated]") is truncated
