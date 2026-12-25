"""Shared utilities for Memory Whole."""

from __future__ import annotations

import datetime as dt
import html
import re
from typing import Any
from urllib.parse import urlsplit

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def slugify(value: str) -> str:
    """Return a URL-safe slug for *value*."""
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = re.sub(r"-+", "-", value).strip("-")
    return value or "item"


def is_safe_http_url(value: Any) -> bool:
    """Return True when *value* is a non-empty http(s) URL without controls."""
    if not isinstance(value, str):
        return False
    candidate = value.strip()
    if not candidate:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
        return False
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def safe_http_url(value: Any, fallback: str = "#") -> str:
    """Return *value* only when it is an http(s) URL, otherwise *fallback*."""
    if not isinstance(value, str) or not is_safe_http_url(value):
        return fallback
    return value.strip()


_NTFY_TOPIC_RE = re.compile(r"[A-Za-z0-9._-]+")


def is_safe_ntfy_topic(value: Any) -> bool:
    """Return True for a safe ntfy.sh topic name.

    Topics are interpolated into a URL path, so reject anything that could
    escape or alter it: whitespace, control characters, schemes, slashes,
    query/fragment delimiters, and ``..`` path traversal.
    """
    if not isinstance(value, str) or not value:
        return False
    if ".." in value:
        return False
    return bool(_NTFY_TOPIC_RE.fullmatch(value))


def strip_html(value: str) -> str:
    """Remove HTML tags, unescape entities, collapse whitespace."""
    text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def summarize_text(value: str, max_sentences: int = 6, max_words: int = 300) -> str:
    """Strip HTML and return up to *max_sentences* sentences and *max_words* words.

    The summary is cut at sentence boundaries first, then at word boundaries;
    oversized final text is marked with an ellipsis.
    """
    if not value.strip():
        return ""
    cleaned = strip_html(value)
    if not cleaned:
        return ""
    sentence_candidates = re.split(r"(?<=[.!?])\s+", cleaned)
    selected: list[str] = []
    for sentence in sentence_candidates:
        if sentence.strip():
            selected.append(sentence.strip())
        if len(selected) >= max_sentences:
            break
    summary = " ".join(selected).strip() or cleaned
    words = summary.split()
    if len(words) > max_words:
        summary = " ".join(words[:max_words]).rstrip(".,;:!?") + "..."
    return summary


def first_non_empty(*values: Any) -> str:
    """Return the first non-empty string, or ``""``."""
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def item_datetime(entry: dict[str, Any]) -> dt.datetime | None:
    """Return the entry's publication time as a UTC datetime, or ``None``.

    Prefer ``published_parsed`` and fall back to ``updated_parsed``. Invalid
    or missing parsed timestamps are ignored.
    """
    for key in ("published_parsed", "updated_parsed"):
        ts = entry.get(key)
        if ts:
            try:
                return dt.datetime(
                    ts[0],
                    ts[1],
                    ts[2],
                    ts[3],
                    ts[4],
                    ts[5],
                    tzinfo=dt.timezone.utc,
                )
            except (TypeError, ValueError):
                continue
    return None


def favicon_for_source(source_name: str) -> str:
    """Return a Google S2 favicon URL for a known or domain-like source name.

    Unknown names use the sanitized first token or ``example.com`` as a
    fallback domain.
    """
    if not source_name:
        return ""
    s = source_name.lower()
    mapping = {
        "cnn": "cnn.com",
        "msnbc": "msnbc.com",
        "fox": "foxnews.com",
        "abc": "abcnews.go.com",
        "cbs": "cbsnews.com",
        "pbs": "pbs.org",
        "npr": "npr.org",
        "ap ": "apnews.com",
        "ny times": "nytimes.com",
        "nyt": "nytimes.com",
        "washington post": "washingtonpost.com",
        "ny post": "nypost.com",
        "the hill": "thehill.com",
        "realclear": "realclearpolitics.com",
        "cnbc": "cnbc.com",
        "breitbart": "breitbart.com",
        "daily wire": "dailywire.com",
        "federalist": "thefederalist.com",
        "intercept": "theintercept.com",
        "democracy now": "democracynow.org",
        "guardian": "theguardian.com",
        "al jazeera": "aljazeera.com",
        "patriots.win": "patriots.win",
        "patriots": "patriots.win",
        "google": "news.google.com",
        "bbc": "bbc.co.uk",
        "drudge": "drudgereport.com",
        "rantingly": "rantingly.com",
        "reuters": "reuters.com",
        "wall street": "wsj.com",
        "wsj": "wsj.com",
        "politico": "politico.com",
        "washington examiner": "washingtonexaminer.com",
        "national review": "nationalreview.com",
        "huffpost": "huffpost.com",
        "mother jones": "motherjones.com",
        "vox": "vox.com",
        "usa today": "usatoday.com",
        "france 24": "france24.com",
    }
    for k, dom in mapping.items():
        if k in s:
            return f"https://www.google.com/s2/favicons?sz=64&domain={dom}"
    token = re.sub(r"[^a-z0-9.-]", "", s.split()[0])
    if token and "." in token:
        return f"https://www.google.com/s2/favicons?sz=64&domain={token}"
    return f"https://www.google.com/s2/favicons?sz=64&domain={token or 'example.com'}"


SOURCE_COLORS = {
    "cnn": "#cc0000",
    "msnbc": "#0066b2",
    "fox": "#003366",
    "abc": "#000000",
    "cbs": "#0f59a0",
    "pbs": "#2638c4",
    "npr": "#5a82a8",
    "ap ": "#ef3e42",
    "ny times": "#1a1a1a",
    "washington post": "#231f20",
    "ny post": "#cf1421",
    "the hill": "#28a0cb",
    "realclear": "#003d6b",
    "cnbc": "#005594",
    "breitbart": "#f1592a",
    "daily wire": "#1b3a5c",
    "federalist": "#b8292f",
    "intercept": "#27ae60",
    "democracy now": "#d35400",
    "guardian": "#052962",
    "al jazeera": "#fa9000",
    "bbc": "#bb1919",
    "google": "#4285f4",
    "patriots": "#b91c1c",
    "drudge": "#222222",
    "rantingly": "#7c3aed",
    "reuters": "#ff8000",
    "wall street": "#0080c3",
    "wsj": "#0080c3",
    "politico": "#256fb8",
    "washington examiner": "#d02027",
    "national review": "#013a6f",
    "huffpost": "#0dbe98",
    "mother jones": "#d42b10",
    "vox": "#f0c830",
    "usa today": "#009bff",
    "france 24": "#0052a5",
}


# Political lean mapping: source name fragment → lean category.
# Used by silence detection to identify coverage asymmetries.
# Categories: left, center-left, center, center-right, right, international
SOURCE_LEAN: dict[str, str] = {
    "cnn": "center-left",
    "msnbc": "left",
    "fox": "right",
    "abc": "center",
    "cbs": "center",
    "pbs": "center-left",
    "npr": "center-left",
    "ap ": "center",
    "ny times": "center-left",
    "washington post": "center-left",
    "ny post": "center-right",
    "the hill": "center",
    "realclear": "center-right",
    "cnbc": "center",
    "breitbart": "right",
    "daily wire": "right",
    "federalist": "right",
    "intercept": "left",
    "democracy now": "left",
    "guardian": "center-left",
    "al jazeera": "international",
    "bbc": "international",
    "google": "center",
    "patriots": "right",
    "drudge": "right",
    "rantingly": "right",
    "reuters": "center",
    "wall street": "center-right",
    "wsj": "center-right",
    "politico": "center",
    "washington examiner": "center-right",
    "national review": "right",
    "huffpost": "left",
    "mother jones": "left",
    "vox": "center-left",
    "usa today": "center",
    "france 24": "international",
}


def color_for_source(source_name: str) -> str:
    """Return a source's mapped hex color, or neutral gray when unknown."""
    s = source_name.lower()
    for k, c in SOURCE_COLORS.items():
        if k in s:
            return c
    return "#6b7280"


def lean_for_source(source_name: str) -> str:
    """Return the source's mapped political lean, or ``"unknown"``."""
    s = source_name.lower()
    for k, lean in SOURCE_LEAN.items():
        if k in s:
            return lean
    return "unknown"


# Lean groupings used by silence detection
LEFT_LEANS = frozenset({"left", "center-left"})
RIGHT_LEANS = frozenset({"right", "center-right"})
