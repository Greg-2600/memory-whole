"""Tests for disappearance alerts."""

import json
import sqlite3
import urllib.error
from datetime import timezone
from unittest.mock import MagicMock, patch

import pytest

import db
from alerts import (
    DisappearanceEvent,
    find_new_disappearances,
    init_alert_tables,
    mark_alerted,
    run_alerts,
    send_ntfy,
    send_webhook,
)


def _setup_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    init_alert_tables(conn)
    return conn


def _insert_gone_story(conn, slug, title, peak=5):
    sid = db.create_story(
        conn, slug=slug, title=title, first_seen="2025-01-01", last_seen="2025-01-05"
    )
    conn.execute(
        "UPDATE stories SET status = 'gone', peak_source_count = ? WHERE id = ?",
        (peak, sid),
    )
    conn.commit()
    return sid


def _insert_gone_story_with_times(conn, slug, title, first_seen, last_seen, peak=5):
    """Like ``_insert_gone_story`` but with caller-chosen timestamp strings."""
    sid = db.create_story(
        conn, slug=slug, title=title, first_seen=first_seen, last_seen=last_seen
    )
    conn.execute(
        "UPDATE stories SET status = 'gone', peak_source_count = ? WHERE id = ?",
        (peak, sid),
    )
    conn.commit()
    return sid


class TestFindDisappearances:
    def test_empty_db(self):
        conn = _setup_db()
        events = find_new_disappearances(conn, min_peak_sources=2)
        assert events == []

    def test_finds_gone_stories_above_threshold(self):
        conn = _setup_db()
        _insert_gone_story(conn, "big-story", "Big Story", peak=5)
        _insert_gone_story(conn, "small-story", "Small Story", peak=1)

        events = find_new_disappearances(conn, min_peak_sources=3)
        assert len(events) == 1
        assert events[0].title == "Big Story"

    def test_threshold_includes_exact_boundary_and_excludes_below(self):
        conn = _setup_db()
        _insert_gone_story(conn, "below", "Below", peak=2)
        exact_id = _insert_gone_story(conn, "exact", "Exact", peak=3)
        _insert_gone_story(conn, "above", "Above", peak=4)

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [(event.title, event.peak_source_count) for event in events] == [
            ("Above", 4),
            ("Exact", 3),
        ]
        assert exact_id in [event.story_id for event in events]

    def test_events_have_stable_peak_then_importance_order(self):
        conn = _setup_db()
        first_id = _insert_gone_story(conn, "lower-score", "Lower Score", peak=5)
        second_id = _insert_gone_story(conn, "higher-score", "Higher Score", peak=5)
        third_id = _insert_gone_story(conn, "most-sources", "Most Sources", peak=6)
        conn.execute(
            "UPDATE stories SET importance_score = 1.0 WHERE id = ?", (first_id,)
        )
        conn.execute(
            "UPDATE stories SET importance_score = 2.0 WHERE id = ?", (second_id,)
        )
        conn.commit()

        expected_ids = [third_id, second_id, first_id]
        for _ in range(2):
            events = find_new_disappearances(conn, min_peak_sources=5)
            assert [event.story_id for event in events] == expected_ids

    def test_does_not_realert(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "repeat", "Repeat Story", peak=5)
        events = find_new_disappearances(conn, min_peak_sources=3)
        assert len(events) == 1

        mark_alerted(conn, [sid])

        events2 = find_new_disappearances(conn, min_peak_sources=3)
        assert len(events2) == 0


class TestMarkAlerted:
    def test_marks_stories(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "test", "Test", peak=4)
        mark_alerted(conn, [sid])

        row = conn.execute(
            "SELECT * FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()
        assert row is not None

    def test_idempotent(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "test", "Test", peak=4)
        mark_alerted(conn, [sid])
        mark_alerted(conn, [sid])  # should not raise

        count = conn.execute(
            "SELECT COUNT(*) AS n FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()["n"]
        assert count == 1

    @patch("alerts.datetime")
    def test_uses_utc_timestamp_from_clock(self, mock_datetime):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "clock", "Clock", peak=4)
        mock_datetime.now.return_value.strftime.return_value = "2025-02-03 04:05:06"

        mark_alerted(conn, [sid])

        row = conn.execute(
            "SELECT alerted_at FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()
        assert row["alerted_at"] == "2025-02-03 04:05:06"
        mock_datetime.now.assert_called_once_with(timezone.utc)


class TestSendNtfy:
    @patch("alerts.urllib.request.urlopen")
    def test_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert send_ntfy("test-topic", "Title", "Body") is True
        mock_urlopen.assert_called_once()

    def test_empty_topic_returns_false(self):
        assert send_ntfy("", "Title", "Body") is False

    @patch("alerts.urllib.request.urlopen")
    def test_unsafe_topics_return_false_without_network(self, mock_urlopen):
        for topic in (
            "../escape",
            "foo/bar",
            "https://evil.example/topic",
            "bad topic",
            "bad\ntopic",
            "bad\x00topic",
            "topic?priority=high",
        ):
            assert send_ntfy(topic, "Title", "Body") is False
        mock_urlopen.assert_not_called()

    @patch("alerts.urllib.request.urlopen", side_effect=Exception("network error"))
    def test_failure_returns_false(self, mock_urlopen):
        assert send_ntfy("topic", "Title", "Body") is False

    @patch("alerts.urllib.request.urlopen")
    def test_non_ascii_title_does_not_raise(self, mock_urlopen):
        """Smart quotes/dashes in titles must not break header encoding."""
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        title = "\u2018Who will be held accountable?\u2019 — fatal \u2014 update\u2026"
        assert send_ntfy("topic", title, "Body with \u2019 quote") is True
        sent_req = mock_urlopen.call_args[0][0]
        sent_title = sent_req.get_header("Title")
        sent_title.encode("latin-1")  # must not raise
        assert "Who will be held accountable?" in sent_title


class TestSendWebhook:
    @patch("alerts.urllib.request.urlopen")
    def test_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert send_webhook("https://example.com/hook", {"key": "val"}) is True

    def test_empty_url_returns_false(self):
        assert send_webhook("", {"key": "val"}) is False

    @patch("alerts.urllib.request.urlopen")
    def test_unsafe_urls_return_false_without_network(self, mock_urlopen):
        for url in (
            "ftp://example.com/hook",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://example.com/hook\r\nX-Test: 1",
            "not a url",
        ):
            assert send_webhook(url, {"key": "val"}) is False
        mock_urlopen.assert_not_called()

    @patch("alerts.urllib.request.urlopen")
    def test_non_2xx_status_returns_false(self, mock_urlopen):
        for status in (302, 404, 500):
            mock_resp = MagicMock()
            mock_resp.status = status
            mock_resp.__enter__ = lambda s: mock_resp
            mock_resp.__exit__ = MagicMock(return_value=False)
            mock_urlopen.return_value = mock_resp

            result = send_webhook("https://example.com/hook", {"key": "val"})
            assert result is False, f"expected status {status} to fail"
        assert mock_urlopen.call_count == 3

    @patch(
        "alerts.urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    )
    def test_url_error_returns_false(self, mock_urlopen):
        assert send_webhook("https://example.com/hook", {"key": "val"}) is False
        mock_urlopen.assert_called_once()


class TestRunAlerts:
    def test_disabled_config(self):
        conn = _setup_db()
        result = run_alerts(conn, {"alerts": {"enabled": False}})
        assert result == 0

    def test_no_alerts_section(self):
        conn = _setup_db()
        result = run_alerts(conn, {})
        assert result == 0

    @patch("alerts.send_ntfy", return_value=True)
    def test_unicode_title_is_preserved_in_alert(self, mock_ntfy):
        conn = _setup_db()
        title = "Café — 日本のニュース 🌍"
        _insert_gone_story(conn, "unicode", title, peak=4)
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }

        assert run_alerts(conn, config) == 1

        assert mock_ntfy.call_args[0][1] == f"Story Disappeared: {title}"

    @patch("alerts.send_ntfy", return_value=True)
    def test_generated_alerts_follow_query_order(self, mock_ntfy):
        conn = _setup_db()
        low_score_id = _insert_gone_story(conn, "low-score", "Low Score", peak=5)
        high_score_id = _insert_gone_story(conn, "high-score", "High Score", peak=5)
        most_sources_id = _insert_gone_story(
            conn, "most-sources", "Most Sources", peak=6
        )
        conn.execute(
            "UPDATE stories SET importance_score = 1.0 WHERE id = ?", (low_score_id,)
        )
        conn.execute(
            "UPDATE stories SET importance_score = 2.0 WHERE id = ?", (high_score_id,)
        )
        conn.commit()
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 5,
            }
        }

        assert run_alerts(conn, config) == 3

        titles = [call.args[1] for call in mock_ntfy.call_args_list]
        assert titles == [
            "Story Disappeared: Most Sources",
            "Story Disappeared: High Score",
            "Story Disappeared: Low Score",
        ]
        alerted_ids = [
            row["story_id"]
            for row in conn.execute(
                "SELECT story_id FROM alerted_stories ORDER BY story_id"
            ).fetchall()
        ]
        assert set(alerted_ids) == {low_score_id, high_score_id, most_sources_id}

    @patch("alerts.send_ntfy", return_value=True)
    def test_sends_alerts_on_disappearance(self, mock_ntfy):
        conn = _setup_db()
        _insert_gone_story(conn, "vanished", "Vanished Story", peak=5)

        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }
        count = run_alerts(conn, config)
        assert count == 1
        mock_ntfy.assert_called_once()

    @patch("alerts.send_ntfy", return_value=True)
    def test_does_not_resend(self, mock_ntfy):
        conn = _setup_db()
        _insert_gone_story(conn, "vanished", "Vanished Story", peak=5)

        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }
        run_alerts(conn, config)
        mock_ntfy.reset_mock()

        # Second run should find nothing new
        count = run_alerts(conn, config)
        assert count == 0
        mock_ntfy.assert_not_called()

    @patch("alerts.urllib.request.urlopen")
    def test_sends_webhook_on_disappearance(self, mock_urlopen, tmp_path):
        conn = sqlite3.connect(tmp_path / "alerts.db")
        conn.row_factory = sqlite3.Row
        db.init_db(conn)
        init_alert_tables(conn)
        sid = _insert_gone_story(
            conn, "vanished-webhook", "Vanished Webhook Story", peak=5
        )

        mock_resp = MagicMock()
        mock_resp.status = 204
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        config = {
            "alerts": {
                "enabled": True,
                "webhook_url": "https://example.com/hook",
                "min_peak_sources": 3,
            }
        }
        try:
            count = run_alerts(conn, config)
            assert count == 1
            mock_urlopen.assert_called_once()
            req = mock_urlopen.call_args[0][0]
            assert req.full_url == "https://example.com/hook"
            assert req.get_method() == "POST"
            assert req.get_header("Content-type") == "application/json"
            payload = json.loads(req.data.decode("utf-8"))
            assert payload["event"] == "story_disappeared"
            assert payload["story_id"] == sid
            assert payload["title"] == "Vanished Webhook Story"
            assert payload["peak_source_count"] == 5
            assert payload["first_seen"] == "2025-01-01"
            assert payload["last_seen"] == "2025-01-05"

            row = conn.execute(
                "SELECT story_id FROM alerted_stories WHERE story_id = ?", (sid,)
            ).fetchone()
            assert row is not None
        finally:
            conn.close()

    @patch(
        "alerts.urllib.request.urlopen",
        side_effect=urllib.error.URLError("network down"),
    )
    def test_failed_delivery_still_marks_alerted(self, mock_urlopen):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "failed", "Failed Delivery Story", peak=5)

        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "webhook_url": "https://example.com/hook",
                "min_peak_sources": 3,
            }
        }
        try:
            assert run_alerts(conn, config) == 0
            assert mock_urlopen.call_count == 2

            row = conn.execute(
                "SELECT story_id FROM alerted_stories WHERE story_id = ?", (sid,)
            ).fetchone()
            assert row is not None

            # A later run must not retry delivery for the already-alerted story.
            assert run_alerts(conn, config) == 0
            assert mock_urlopen.call_count == 2
        finally:
            conn.close()


class TestDisappearanceEvent:
    def test_dataclass(self):
        e = DisappearanceEvent(
            story_id=1,
            title="Test",
            peak_source_count=5,
            importance_score=10.0,
            first_seen="2025-01-01",
            last_seen="2025-01-05",
        )
        assert e.story_id == 1
        assert e.peak_source_count == 5


class TestAdditionalAlertCoverage:
    def test_threshold_includes_exact_minimum(self):
        conn = _setup_db()
        exact = _insert_gone_story(conn, "exact", "Exact Threshold", peak=3)
        _insert_gone_story(conn, "below", "Below Threshold", peak=2)
        active = db.create_story(
            conn,
            slug="active",
            title="Still Active",
            first_seen="2025-01-01",
            last_seen="2025-01-05",
        )
        conn.execute("UPDATE stories SET peak_source_count = 3 WHERE id = ?", (active,))
        conn.commit()

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [event.story_id for event in events] == [exact]

    def test_find_initializes_missing_alert_table(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db.init_db(conn)

        assert find_new_disappearances(conn) == []
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name = 'alerted_stories'"
        ).fetchone()
        assert table is not None

    def test_mark_alerted_empty_and_duplicate_ids(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "duplicate", "Duplicate", peak=4)

        mark_alerted(conn, [])
        mark_alerted(conn, [sid, sid])

        count = conn.execute(
            "SELECT COUNT(*) AS n FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()["n"]
        assert count == 1

    @patch("alerts.send_ntfy")
    @patch("alerts.send_webhook")
    def test_enabled_run_with_no_events_does_not_send(self, mock_webhook, mock_ntfy):
        conn = _setup_db()

        result = run_alerts(
            conn,
            {
                "alerts": {
                    "enabled": True,
                    "ntfy_topic": "test-topic",
                    "webhook_url": "https://example.com/hook",
                }
            },
        )

        assert result == 0
        mock_ntfy.assert_not_called()
        mock_webhook.assert_not_called()

    @patch("alerts.send_ntfy")
    @patch("alerts.send_webhook")
    def test_run_without_channels_marks_event_but_sends_nothing(
        self, mock_webhook, mock_ntfy
    ):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "no-channel", "No Channel", peak=5)

        assert run_alerts(conn, {"alerts": {"enabled": True}}) == 0
        mock_ntfy.assert_not_called()
        mock_webhook.assert_not_called()
        assert find_new_disappearances(conn) == []
        row = conn.execute(
            "SELECT story_id FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()
        assert row is not None


class TestAdditionalDeliveryBoundaries:
    @patch("alerts.urllib.request.urlopen")
    def test_ntfy_non_200_status_returns_false(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 201
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert send_ntfy("test-topic", "Title", "Body") is False

    @patch("alerts.urllib.request.urlopen")
    def test_webhook_299_status_is_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.status = 299
        mock_resp.__enter__ = lambda s: mock_resp
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp

        assert send_webhook("https://example.com/hook", {"key": "val"}) is True


class TestThresholdBoundaries:
    """min_peak_sources boundary values and status filtering."""

    def test_zero_threshold_includes_every_gone_story(self):
        conn = _setup_db()
        zero = _insert_gone_story(conn, "zero-peak", "Zero Peak", peak=0)
        one = _insert_gone_story(conn, "one-peak", "One Peak", peak=1)
        five = _insert_gone_story(conn, "five-peak", "Five Peak", peak=5)

        events = find_new_disappearances(conn, min_peak_sources=0)

        assert {e.story_id for e in events} == {zero, one, five}

    def test_negative_threshold_still_includes_all_gone_stories(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "neg-threshold", "Negative Threshold", peak=1)

        events = find_new_disappearances(conn, min_peak_sources=-5)

        assert [e.story_id for e in events] == [sid]

    def test_peak_zero_is_excluded_when_threshold_is_one(self):
        conn = _setup_db()
        _insert_gone_story(conn, "zero-peak", "Zero Peak", peak=0)

        assert find_new_disappearances(conn, min_peak_sources=1) == []

    def test_threshold_above_every_peak_returns_nothing(self):
        conn = _setup_db()
        _insert_gone_story(conn, "small-peak", "Small Peak", peak=2)

        assert find_new_disappearances(conn, min_peak_sources=3) == []

    def test_only_gone_stories_alert_even_above_threshold(self):
        conn = _setup_db()
        gone = _insert_gone_story(conn, "gone-story", "Gone Story", peak=9)
        fading = db.create_story(
            conn,
            slug="fading-story",
            title="Fading Story",
            first_seen="2025-01-01",
            last_seen="2025-01-05",
        )
        conn.execute(
            "UPDATE stories SET status = 'fading', peak_source_count = 9 WHERE id = ?",
            (fading,),
        )
        conn.commit()

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [e.story_id for e in events] == [gone]

    def test_events_sorted_by_peak_then_importance(self):
        conn = _setup_db()
        low = _insert_gone_story(conn, "low-importance", "Low Importance", peak=5)
        conn.execute("UPDATE stories SET importance_score = 1.0 WHERE id = ?", (low,))
        high = _insert_gone_story(conn, "high-importance", "High Importance", peak=5)
        conn.execute("UPDATE stories SET importance_score = 9.0 WHERE id = ?", (high,))
        top = _insert_gone_story(conn, "top-peak", "Top Peak", peak=7)
        conn.execute("UPDATE stories SET importance_score = 0.5 WHERE id = ?", (top,))
        conn.commit()

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [e.story_id for e in events] == [top, high, low]


class TestEmptyFeedInputs:
    """Alerts on empty databases and other empty-shaped feed inputs."""

    @pytest.mark.parametrize("threshold", [-2, 0, 1, 3, 99])
    def test_empty_db_returns_no_events_for_any_threshold(self, threshold):
        conn = _setup_db()

        assert find_new_disappearances(conn, min_peak_sources=threshold) == []

    def test_db_with_only_live_stories_returns_no_events(self):
        conn = _setup_db()
        for slug, status in (("live-active", "active"), ("live-fading", "fading")):
            sid = db.create_story(
                conn,
                slug=slug,
                title=slug,
                first_seen="2025-01-01",
                last_seen="2025-01-05",
            )
            conn.execute(
                "UPDATE stories SET status = ?, peak_source_count = 12 WHERE id = ?",
                (status, sid),
            )
        conn.commit()

        # Even a zero threshold must not resurrect stories that never went 'gone'.
        assert find_new_disappearances(conn, min_peak_sources=0) == []

    def test_story_with_empty_title_is_still_detected(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "untitled", "", peak=4)

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [e.story_id for e in events] == [sid]
        assert events[0].title == ""

    @patch("alerts.send_ntfy")
    @patch("alerts.send_webhook")
    def test_run_alerts_with_empty_feed_sends_nothing(self, mock_webhook, mock_ntfy):
        conn = _setup_db()
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "webhook_url": "https://example.com/hook",
                "min_peak_sources": 0,
            }
        }

        assert run_alerts(conn, config) == 0
        mock_ntfy.assert_not_called()
        mock_webhook.assert_not_called()


class TestDuplicateAlertSuppression:
    """A story must never be alerted twice across runs or manual marks."""

    @patch("alerts.send_ntfy", return_value=True)
    def test_later_run_alerts_only_newly_gone_stories(self, mock_ntfy):
        conn = _setup_db()
        _insert_gone_story(conn, "first-story", "First Story", peak=5)
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }

        assert run_alerts(conn, config) == 1
        _insert_gone_story(conn, "second-story", "Second Story", peak=6)

        assert run_alerts(conn, config) == 1
        assert mock_ntfy.call_count == 2
        first_title = mock_ntfy.call_args_list[0][0][1]
        second_title = mock_ntfy.call_args_list[1][0][1]
        assert "First Story" in first_title
        assert "Second Story" in second_title
        assert "First Story" not in second_title

    @patch("alerts.send_ntfy", return_value=True)
    def test_manually_marked_story_is_suppressed(self, mock_ntfy):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "suppressed", "Suppressed Story", peak=5)
        mark_alerted(conn, [sid])
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }

        assert run_alerts(conn, config) == 0
        mock_ntfy.assert_not_called()

    def test_reinitializing_alert_tables_keeps_state_without_duplicates(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "persist", "Persist Story", peak=4)
        mark_alerted(conn, [sid])

        init_alert_tables(conn)  # CREATE TABLE IF NOT EXISTS must be a no-op

        count = conn.execute(
            "SELECT COUNT(*) AS n FROM alerted_stories WHERE story_id = ?", (sid,)
        ).fetchone()["n"]
        assert count == 1
        assert find_new_disappearances(conn, min_peak_sources=3) == []


class TestMissingOrMalformedTimestamps:
    """first_seen/last_seen are free-form TEXT; alerts must not choke on them."""

    def test_empty_timestamps_are_passed_through(self):
        conn = _setup_db()
        sid = _insert_gone_story_with_times(conn, "blank-times", "Blank Times", "", "")

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [e.story_id for e in events] == [sid]
        assert events[0].first_seen == ""
        assert events[0].last_seen == ""

    def test_malformed_timestamps_are_passed_through(self):
        conn = _setup_db()
        sid = _insert_gone_story_with_times(
            conn, "weird-times", "Weird Times", "not-a-date", "2025-99-99"
        )

        events = find_new_disappearances(conn, min_peak_sources=3)

        assert [e.story_id for e in events] == [sid]
        assert events[0].first_seen == "not-a-date"
        assert events[0].last_seen == "2025-99-99"

    def test_null_timestamp_is_rejected_by_schema(self):
        conn = _setup_db()
        sid = _insert_gone_story(conn, "null-times", "Null Times", peak=4)

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE stories SET first_seen = NULL WHERE id = ?", (sid,))

    @patch("alerts.send_ntfy", return_value=True)
    def test_alert_body_renders_with_empty_timestamps(self, mock_ntfy):
        conn = _setup_db()
        _insert_gone_story_with_times(conn, "blank-body", "Blank Body", "", "")
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }

        assert run_alerts(conn, config) == 1
        body = mock_ntfy.call_args[0][2]
        assert "Peak: 5 sources" in body
        assert "Active:  \u2192 " in body  # empty timestamps render without crashing
        assert "Score: 0.0" in body

    @patch("alerts.send_ntfy", return_value=True)
    def test_alert_body_renders_with_malformed_timestamps(self, mock_ntfy):
        conn = _setup_db()
        _insert_gone_story_with_times(
            conn, "weird-body", "Weird Body", "not-a-date", "2025-99-99"
        )
        config = {
            "alerts": {
                "enabled": True,
                "ntfy_topic": "test-topic",
                "min_peak_sources": 3,
            }
        }

        assert run_alerts(conn, config) == 1
        body = mock_ntfy.call_args[0][2]
        assert "Active: not-a-date \u2192 2025-99-99" in body
