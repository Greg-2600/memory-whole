"""Disappearance alerts: notify when significant stories vanish from all feeds.

Supports two notification channels:
  1. ntfy.sh — free, open-source push notifications (https://ntfy.sh)
  2. Webhook — generic JSON POST to any URL

Alerts fire when a story that previously reached a peak source count above
the configured threshold transitions to 'gone' status.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from utils import is_safe_http_url, is_safe_ntfy_topic

log = logging.getLogger(__name__)

# Internal table to track which stories we already alerted on
_ALERT_SCHEMA = """\
CREATE TABLE IF NOT EXISTS alerted_stories (
    story_id   INTEGER PRIMARY KEY REFERENCES stories(id) ON DELETE CASCADE,
    alerted_at TEXT NOT NULL
);
"""


@dataclass
class DisappearanceEvent:
    """A story that just transitioned to 'gone'."""

    story_id: int
    title: str
    peak_source_count: int
    importance_score: float
    first_seen: str
    last_seen: str


def init_alert_tables(conn: sqlite3.Connection) -> None:
    """Create the alerted_stories table if it doesn't exist."""
    conn.executescript(_ALERT_SCHEMA)
    conn.commit()


def find_new_disappearances(
    conn: sqlite3.Connection,
    min_peak_sources: int = 3,
) -> list[DisappearanceEvent]:
    """Find stories that are now 'gone' but haven't been alerted yet.

    Only returns stories whose peak_source_count meets the threshold.
    """
    init_alert_tables(conn)

    rows = conn.execute(
        """SELECT s.id, s.representative_title, s.peak_source_count,
                  s.importance_score, s.first_seen, s.last_seen
           FROM stories s
           WHERE s.status = 'gone'
             AND s.peak_source_count >= ?
             AND s.id NOT IN (SELECT story_id FROM alerted_stories)
           ORDER BY s.peak_source_count DESC, s.importance_score DESC""",
        (min_peak_sources,),
    ).fetchall()

    return [
        DisappearanceEvent(
            story_id=r["id"],
            title=r["representative_title"],
            peak_source_count=r["peak_source_count"],
            importance_score=float(r["importance_score"]),
            first_seen=r["first_seen"],
            last_seen=r["last_seen"],
        )
        for r in rows
    ]


def mark_alerted(conn: sqlite3.Connection, story_ids: list[int]) -> None:
    """Record that these stories have been alerted so we don't re-send."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for sid in story_ids:
        conn.execute(
            "INSERT OR IGNORE INTO alerted_stories (story_id, alerted_at) VALUES (?, ?)",
            (sid, now),
        )
    conn.commit()


def _sanitize_header(value: str) -> str:
    """Fold a header value into latin-1 (HTTP headers can't carry UTF-8).

    urllib encodes header values as latin-1, so smart quotes, em dashes
    and the like raise UnicodeEncodeError at send time. Map the common
    offenders to ASCII and replace the rest with '?'.
    """
    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for src, dst in replacements.items():
        value = value.replace(src, dst)
    return value.encode("latin-1", errors="replace").decode("latin-1")


def send_ntfy(topic: str, title: str, body: str, priority: str = "default") -> bool:
    """Send a push notification via ntfy.sh. Returns True on success."""
    if not is_safe_ntfy_topic(topic):
        return False
    url = f"https://ntfy.sh/{topic}"
    data = body.encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Title": _sanitize_header(title),
            "Priority": priority,
            "Tags": "newspaper,warning",
        },
    )
    try:
        with urllib.request.urlopen(
            req, timeout=10
        ) as resp:  # nosec B310 – URL always ntfy.sh, operator config only
            return resp.status == 200
    except (urllib.error.URLError, OSError) as exc:
        log.warning("ntfy send failed: %s", exc)
        return False
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # Preserve resilience for unexpected transport/library errors.
        log.warning("ntfy send failed: %s", exc)
        return False


def send_webhook(webhook_url: str, payload: dict[str, Any]) -> bool:
    """POST JSON to a webhook URL. Returns True on success."""
    if not is_safe_http_url(webhook_url):
        return False
    webhook_url = webhook_url.strip()
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(
            req, timeout=10
        ) as resp:  # nosec B310 – webhook_url from operator config, never user input
            return 200 <= resp.status < 300
    except (urllib.error.URLError, OSError) as exc:
        log.warning("webhook send failed: %s", exc)
        return False
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.warning("webhook send failed: %s", exc)
        return False


def run_alerts(conn: sqlite3.Connection, config: dict[str, Any]) -> int:
    """Check for new disappearances and send notifications.

    Returns the number of alerts sent.
    """
    alert_cfg = config.get("alerts", {})
    if not alert_cfg.get("enabled", False):
        return 0

    min_peak = int(alert_cfg.get("min_peak_sources", 3))
    ntfy_topic = str(alert_cfg.get("ntfy_topic", "")).strip()
    webhook_url = str(alert_cfg.get("webhook_url", "")).strip()

    events = find_new_disappearances(conn, min_peak_sources=min_peak)
    if not events:
        return 0

    sent = 0
    alerted_ids: list[int] = []

    for event in events:
        title = f"Story Disappeared: {event.title[:80]}"
        body = (
            f"Peak: {event.peak_source_count} sources\n"
            f"Active: {event.first_seen} → {event.last_seen}\n"
            f"Score: {event.importance_score:.1f}"
        )

        ok = False
        if ntfy_topic:
            ok = send_ntfy(ntfy_topic, title, body, priority="high") or ok
        if webhook_url:
            payload = {
                "event": "story_disappeared",
                "story_id": event.story_id,
                "title": event.title,
                "peak_source_count": event.peak_source_count,
                "importance_score": event.importance_score,
                "first_seen": event.first_seen,
                "last_seen": event.last_seen,
            }
            ok = send_webhook(webhook_url, payload) or ok

        if ok:
            sent += 1
        alerted_ids.append(event.story_id)

    # Mark all as alerted even if delivery failed to avoid spam
    mark_alerted(conn, alerted_ids)
    log.info("Sent %d disappearance alerts (%d events)", sent, len(events))
    return sent
