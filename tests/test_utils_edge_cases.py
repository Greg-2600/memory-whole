"""Edge-case coverage for the shared ``utils`` helpers.

Complements tests/test_utils.py by pinning behaviour around empty and
``None``-ish inputs, unicode and whitespace handling, boundary values
for the summarizer limits, and error paths (invalid IPv6 URLs, malformed
timestamp tuples) — all fully offline and deterministic.

Two characterisation tests pin current error behaviour (``IndexError``
for parsed timestamp tuples with fewer than six fields, and for
whitespace-only source names in ``favicon_for_source``). They document
the status quo so a future hardening pass updates them deliberately.
"""

from __future__ import annotations

import datetime as dt

import pytest

from utils import (
    color_for_source,
    favicon_for_source,
    first_non_empty,
    is_safe_http_url,
    is_safe_ntfy_topic,
    item_datetime,
    lean_for_source,
    safe_http_url,
    slugify,
    strip_html,
    summarize_text,
)

# ---------------------------------------------------------------------------
# slugify
# ---------------------------------------------------------------------------


def test_slugify_empty_and_whitespace_inputs() -> None:
    """Blank, whitespace-only, and punctuation-only inputs all fall back."""
    assert slugify("") == "item"
    assert slugify("   ") == "item"
    assert slugify("\t\n ") == "item"
    assert slugify("---") == "item"
    assert slugify("***") == "item"
    assert slugify("!!! ???") == "item"


def test_slugify_unicode_and_mixed_case() -> None:
    """Non-ASCII characters are dropped; case is folded; numbers survive."""
    assert slugify("Nürnberg 2026!") == "n-rnberg-2026"
    assert slugify("🎉 Party") == "party"
    assert slugify("Hello — World") == "hello-world"
    assert slugify("MiXeD CaSe 123") == "mixed-case-123"


# ---------------------------------------------------------------------------
# is_safe_http_url / safe_http_url
# ---------------------------------------------------------------------------


def test_safe_http_url_invalid_ipv6_is_error_path_not_crash() -> None:
    """urlsplit raises ValueError for malformed IPv6 hosts; it is contained."""
    for value in ("http://[::1", "https://[not-an-ip]/path"):
        assert is_safe_http_url(value) is False
        assert safe_http_url(value, "fallback") == "fallback"


def test_safe_http_url_non_string_inputs() -> None:
    """None, bytes, numbers, and containers are rejected without crashing."""
    for value in (None, 123, 1.5, b"https://example.com", ["https://example.com"]):
        assert is_safe_http_url(value) is False
        assert safe_http_url(value, "fallback") == "fallback"
    assert safe_http_url(None) == "#"


def test_safe_http_url_unicode_and_authority_edges() -> None:
    """Unicode netlocs, ports, and userinfo are accepted; controls rejected."""
    assert is_safe_http_url("https://exämple.com/p") is True
    assert is_safe_http_url("https://example.com:8443/x") is True
    assert is_safe_http_url("https://user:pass@example.com/") is True
    for value in ("https://example.com/a\tb", "https://example.com/\x7fbad"):
        assert is_safe_http_url(value) is False
    # Characterisation: zero-width space is not whitespace for ``str.isspace``
    # and therefore passes the control-character filter today.
    assert is_safe_http_url("https://example.com/\u200bzero-width") is True


# ---------------------------------------------------------------------------
# is_safe_ntfy_topic
# ---------------------------------------------------------------------------


def test_ntfy_topic_boundary_characters() -> None:
    """Single characters, digits, dots-without-traversal, and long topics."""
    for value in ("a", "0", "-", "_", ".", "a.b", "A" * 500):
        assert is_safe_ntfy_topic(value) is True


def test_ntfy_topic_rejects_traversal_unicode_and_controls() -> None:
    """Path traversal, unicode, punctuation, and control chars are refused."""
    for value in ("..", "a..b", "../x", "ünicode", "topic;", "topic\x00", " "):
        assert is_safe_ntfy_topic(value) is False


def test_ntfy_topic_none_and_non_string() -> None:
    """None and non-string values are rejected."""
    for value in (None, 123, ["news"]):
        assert is_safe_ntfy_topic(value) is False


# ---------------------------------------------------------------------------
# strip_html
# ---------------------------------------------------------------------------


def test_strip_html_empty_and_whitespace() -> None:
    """Blank inputs and whitespace-only text strip to empty strings."""
    assert strip_html("") == ""
    assert strip_html("   ") == ""
    assert strip_html("\t\n\r ") == ""


def test_strip_html_unclosed_and_lone_angle_brackets() -> None:
    """Unclosed tags are stripped; lone angle brackets survive as text."""
    assert strip_html("<p>unclosed") == "unclosed"
    assert strip_html("<") == "<"
    assert strip_html(">") == ">"
    assert strip_html("a < b") == "a < b"
    assert strip_html("<<>>") == ">"


def test_strip_html_nested_tags_and_entities() -> None:
    """Nested tags collapse; named and numeric entities are unescaped."""
    assert strip_html("<b>bold</b><i>x</i>") == "bold x"
    assert strip_html("<div><p><span>deep</span></p></div>") == "deep"
    assert strip_html("&amp;&amp;") == "&&"
    assert strip_html("&#65;&#66;") == "AB"
    assert strip_html("&nbsp;x&nbsp;") == "x"


def test_strip_html_unicode_whitespace_collapsed() -> None:
    """Non-breaking spaces and unicode whitespace collapse to single spaces."""
    assert strip_html("text with \u00a0nbsp\u00a0") == "text with nbsp"
    assert strip_html("Grüße \u2003 Welt") == "Grüße Welt"


def test_strip_html_tag_with_gt_in_attribute() -> None:
    """A ``>`` inside an attribute ends the tag early (current behaviour)."""
    assert strip_html("<a href='x>y'>link</a>") == "y'>link"


# ---------------------------------------------------------------------------
# summarize_text
# ---------------------------------------------------------------------------


def test_summarize_word_limit_boundaries() -> None:
    """Exact word limit keeps text; exceeding it trims and marks with dots."""
    assert summarize_text("one two three", max_words=3) == "one two three"
    assert summarize_text("one two three", max_words=0) == "..."
    assert summarize_text("word " * 10, max_words=5) == "word word word word word..."


def test_summarize_ellipsis_strips_trailing_punctuation() -> None:
    """A trimmed summary drops trailing sentence punctuation before dots."""
    assert summarize_text("a, b, c, d, e. f", max_words=5) == "a, b, c, d, e..."


def test_summarize_sentence_limit_boundaries() -> None:
    """Sentence limit 0 and negative values still yield the first sentence."""
    assert summarize_text("One. Two. Three.", max_sentences=0) == "One."
    assert summarize_text("One. Two.", max_sentences=-1) == "One."
    assert summarize_text("One. Two.", max_sentences=1) == "One."


def test_summarize_html_only_and_blank_inputs() -> None:
    """Markup-only content and whitespace collapse to empty summaries."""
    assert summarize_text("<p></p>") == ""
    assert summarize_text("   ") == ""
    assert summarize_text("") == ""


def test_summarize_no_sentence_punctuation_and_unicode() -> None:
    """Text without terminators is kept whole; unicode survives intact."""
    assert summarize_text("one two three") == "one two three"
    assert summarize_text("Grüße aus Nürnberg! Schöner Tag.") == (
        "Grüße aus Nürnberg! Schöner Tag."
    )


# ---------------------------------------------------------------------------
# first_non_empty
# ---------------------------------------------------------------------------


def test_first_non_empty_no_arguments() -> None:
    """Calling with no values at all returns the empty string."""
    assert first_non_empty() == ""


def test_first_non_empty_whitespace_and_type_edges() -> None:
    """Whitespace-only strings and non-string values are skipped."""
    assert first_non_empty("", None, "   ", "\t") == ""
    assert first_non_empty(42, b"bytes", [], {}, "ok") == "ok"
    assert first_non_empty("  Grüße  ", "x") == "Grüße"


# ---------------------------------------------------------------------------
# item_datetime
# ---------------------------------------------------------------------------


def test_item_datetime_missing_and_none_values() -> None:
    """Empty dicts and None timestamps yield None."""
    assert item_datetime({}) is None
    assert item_datetime({"published_parsed": None, "updated_parsed": None}) is None
    assert item_datetime({"published_parsed": (), "updated_parsed": None}) is None


def test_item_datetime_empty_published_tuple_falls_back() -> None:
    """A falsy published tuple (empty) falls through to updated_parsed."""
    result = item_datetime(
        {"published_parsed": (), "updated_parsed": (2026, 1, 2, 3, 4, 5, 6, 7, 8)}
    )
    assert result == dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc)


def test_item_datetime_invalid_timestamps_return_none() -> None:
    """Type, value, and range errors are contained and yield None."""
    cases = [
        {"published_parsed": ("a", "b", "c", "d", "e", "f")},  # TypeError
        {"published_parsed": (2026.5, 1, 2, 3, 4, 5)},  # TypeError
        {"published_parsed": (2026, 13, 1, 0, 0, 0)},  # ValueError
        {"published_parsed": (2026, 1, 40, 0, 0, 0)},  # ValueError
        {"published_parsed": (2026, -1, 1, 0, 0, 0)},  # ValueError
        {"published_parsed": (0, 0, 0, 0, 0, 0)},  # ValueError
    ]
    for entry in cases:
        assert item_datetime(entry) is None


def test_item_datetime_invalid_published_falls_back_to_updated() -> None:
    """A bad published tuple does not block a valid updated tuple."""
    result = item_datetime(
        {
            "published_parsed": ("a", "b", "c", "d", "e", "f"),
            "updated_parsed": (2026, 1, 2, 3, 4, 5, 6, 7, 8),
        }
    )
    assert result == dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc)


def test_item_datetime_short_tuple_raises_index_error() -> None:
    """Characterisation: tuples under six fields raise IndexError today."""
    with pytest.raises(IndexError):
        item_datetime({"published_parsed": (2026, 1, 2)})


# ---------------------------------------------------------------------------
# favicon_for_source
# ---------------------------------------------------------------------------


def test_favicon_empty_name() -> None:
    """An empty source name yields an empty string (no favicon)."""
    assert favicon_for_source("") == ""


def test_favicon_unknown_and_domain_like_names() -> None:
    """Unknown names fall back to the first token or example.com."""
    assert "domain=unknown" in favicon_for_source("Unknown")
    assert "domain=foo.bar" in favicon_for_source("foo.bar baz")
    assert "domain=example.com" in favicon_for_source("???")
    assert "domain=the" in favicon_for_source("The Daily --- Beast")


def test_favicon_known_and_unicode_names() -> None:
    """Substring matches win, including after unicode prefixes."""
    assert "domain=apnews.com" in favicon_for_source("ap News")
    assert "domain=patriots.win" in favicon_for_source("Patriots Win")
    assert "domain=nytimes.com" in favicon_for_source("NY Times — Nürnberg")


def test_favicon_whitespace_only_name_raises_index_error() -> None:
    """Characterisation: whitespace-only names raise IndexError today."""
    with pytest.raises(IndexError):
        favicon_for_source("   ")


# ---------------------------------------------------------------------------
# color_for_source / lean_for_source
# ---------------------------------------------------------------------------


def test_color_and_lean_blank_and_unicode_inputs() -> None:
    """Blank and unicode-unknown names map to the neutral defaults."""
    assert color_for_source("") == "#6b7280"
    assert color_for_source("   ") == "#6b7280"
    assert color_for_source("Ünicode Source") == "#6b7280"
    assert lean_for_source("") == "unknown"
    assert lean_for_source("   ") == "unknown"
    assert lean_for_source("Nürnberg News") == "unknown"


def test_color_and_lean_case_insensitive_substring_matching() -> None:
    """Matching is case-insensitive substring search, unicode-safe."""
    assert color_for_source("GRÜNER CNN") == "#cc0000"
    assert lean_for_source("WALL STREET JOURNAL") == "center-right"
    assert lean_for_source("  CNN  ") == "center-left"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
