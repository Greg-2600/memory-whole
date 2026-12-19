"""Unit tests for the utils module."""

import datetime as dt
import unittest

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


class TestSlugify(unittest.TestCase):
    def test_basic(self) -> None:
        self.assertEqual(slugify("Hello World!"), "hello-world")

    def test_special_chars(self) -> None:
        self.assertEqual(slugify("A & B / C"), "a-b-c")

    def test_empty_returns_item(self) -> None:
        self.assertEqual(slugify("***"), "item")

    def test_whitespace(self) -> None:
        self.assertEqual(slugify("  lots   of   spaces  "), "lots-of-spaces")


class TestSafeHttpUrl(unittest.TestCase):
    def test_accepts_http_and_https(self) -> None:
        for value in (
            "http://example.com",
            "https://example.com/path?q=1#frag",
            "  https://example.com/trimmed  ",
        ):
            with self.subTest(value=value):
                self.assertTrue(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value), value.strip())

    def test_rejects_non_http_schemes(self) -> None:
        for value in (
            "javascript:alert(1)",
            "data:text/html,<h1>hi</h1>",
            "file:///etc/passwd",
            "ftp://example.com/file",
            "mailto:someone@example.com",
            "//example.com/protocol-relative",
            "https:///missing-host",
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value), "#")
                self.assertEqual(safe_http_url(value, ""), "")

    def test_rejects_blank_control_and_non_string_values(self) -> None:
        for value in (
            "",
            "   ",
            "https://example.com/\x00bad",
            "https://example.com/\nline",
            "https://example.com/a b",
            None,
            123,
            ["https://example.com"],
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value, "fallback"), "fallback")

    def test_accepts_mixed_case_schemes(self) -> None:
        for value in (
            "HTTP://example.com",
            "HtTpS://example.com/path?q=1",
        ):
            with self.subTest(value=value):
                self.assertTrue(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value), value)

    def test_rejects_mixed_case_dangerous_schemes(self) -> None:
        for value in (
            "JavaScript:alert(1)",
            "DATA:text/html,<h1>hi</h1>",
            "FILE:///etc/passwd",
            "FTP://example.com/file",
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value), "#")

    def test_rejects_each_control_character_class(self) -> None:
        for value in (
            "https://example.com/\tbad",
            "https://example.com/\rbad",
            "https://example.com/\nbad",
            "https://example.com/\x00bad",
            "https://example.com/\x1fbad",
            "https://example.com/\x7fbad",
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value, "fallback"), "fallback")

    def test_rejects_missing_host_variants(self) -> None:
        for value in (
            "http://",
            "https://",
            "http:///path",
            "https://?q=1",
            "https://#fragment",
            "http:example.com/path",
            "https:///missing-host",
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value, "fallback"), "fallback")

    def test_rejects_embedded_whitespace_but_trims_edges(self) -> None:
        self.assertTrue(is_safe_http_url(" \t https://example.com/path \n"))
        self.assertEqual(
            safe_http_url(" \t https://example.com/path \n"),
            "https://example.com/path",
        )
        for value in (
            "https://example.com/a b",
            "https://example.com/a\tb",
            "https://example.com/a\nb",
            "https://example.com/a\xa0b",
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_http_url(value))
                self.assertEqual(safe_http_url(value), "#")


class TestSafeNtfyTopic(unittest.TestCase):
    def test_accepts_plain_topic_characters(self) -> None:
        for value in ("news", "daily-alerts", "team_1", "example.topic"):
            with self.subTest(value=value):
                self.assertTrue(is_safe_ntfy_topic(value))

    def test_rejects_path_and_control_characters(self) -> None:
        for value in (
            "",
            "../secret",
            "topic/name",
            "topic?query=1",
            "topic#fragment",
            "topic name",
            "topic\nline",
            None,
        ):
            with self.subTest(value=value):
                self.assertFalse(is_safe_ntfy_topic(value))


class TestStripHtml(unittest.TestCase):
    def test_removes_tags(self) -> None:
        self.assertEqual(strip_html("<p>hello</p>"), "hello")

    def test_unescapes_entities(self) -> None:
        self.assertEqual(strip_html("&amp; &lt;"), "& <")

    def test_collapses_whitespace(self) -> None:
        self.assertNotIn("  ", strip_html("<p>a</p>  <p>b</p>"))


class TestSummarize(unittest.TestCase):
    def test_respects_sentence_limit(self) -> None:
        text = "One. Two. Three. Four. Five."
        result = summarize_text(text, max_sentences=2, max_words=100)
        self.assertEqual(result, "One. Two.")

    def test_respects_word_limit(self) -> None:
        text = " ".join(["word"] * 50)
        result = summarize_text(text, max_sentences=100, max_words=5)
        self.assertTrue(result.endswith("..."))
        self.assertLessEqual(len(result.split()), 6)  # 5 words + "..."

    def test_empty_input(self) -> None:
        self.assertEqual(summarize_text(""), "")
        self.assertEqual(summarize_text("   "), "")

    def test_html_is_stripped(self) -> None:
        result = summarize_text("<b>Bold text</b>. Second.", max_sentences=1)
        self.assertNotIn("<b>", result)
        self.assertIn("Bold text", result)


class TestFirstNonEmpty(unittest.TestCase):
    def test_returns_first(self) -> None:
        self.assertEqual(first_non_empty("", None, "  hi  ", "x"), "hi")

    def test_returns_empty_on_all_empty(self) -> None:
        self.assertEqual(first_non_empty("", None, "   "), "")

    def test_non_string_skipped(self) -> None:
        self.assertEqual(first_non_empty(42, [], "ok"), "ok")


class TestItemDatetime(unittest.TestCase):
    def test_published_parsed(self) -> None:
        entry = {"published_parsed": dt.datetime(2026, 1, 15, 10, 0, 0).timetuple()}
        result = item_datetime(entry)
        self.assertEqual(
            result, dt.datetime(2026, 1, 15, 10, 0, 0, tzinfo=dt.timezone.utc)
        )

    def test_updated_parsed_fallback(self) -> None:
        entry = {"updated_parsed": dt.datetime(2026, 6, 1, 8, 0, 0).timetuple()}
        result = item_datetime(entry)
        self.assertIsNotNone(result)

    def test_no_date_returns_none(self) -> None:
        self.assertIsNone(item_datetime({}))
        self.assertIsNone(item_datetime({"published_parsed": None}))


class TestFavicon(unittest.TestCase):
    def test_known_sources(self) -> None:
        for name, expected_domain in [
            ("CNN Top Stories", "cnn.com"),
            ("BBC (US & Canada)", "bbc.co.uk"),
            ("NPR News", "npr.org"),
            ("NY Times", "nytimes.com"),
            ("Breitbart", "breitbart.com"),
            ("Al Jazeera", "aljazeera.com"),
        ]:
            url = favicon_for_source(name)
            self.assertIn(expected_domain, url, f"Failed for {name}")

    def test_empty_returns_empty(self) -> None:
        self.assertEqual(favicon_for_source(""), "")


class TestColorForSource(unittest.TestCase):
    def test_known_sources_have_color(self) -> None:
        self.assertEqual(color_for_source("CNN Top Stories"), "#cc0000")
        self.assertEqual(color_for_source("BBC News"), "#bb1919")

    def test_unknown_source_returns_gray(self) -> None:
        result = color_for_source("Unknown Random Source")
        self.assertEqual(result, "#6b7280")

    def test_source_matching_is_case_insensitive(self) -> None:
        self.assertEqual(color_for_source("cNN Breaking"), "#cc0000")

    def test_new_sources_have_colors(self) -> None:
        for name in [
            "ABC News",
            "CBS News",
            "PBS NewsHour",
            "NY Times",
            "Breitbart",
            "Daily Wire",
            "The Intercept",
            "Al Jazeera",
            "The Guardian US",
        ]:
            color = color_for_source(name)
            self.assertNotEqual(color, "#6b7280", f"{name} should have a color")


class TestLeanForSource(unittest.TestCase):
    def test_known_and_unknown_sources(self) -> None:
        self.assertEqual(lean_for_source("FOX News"), "right")
        self.assertEqual(lean_for_source("Reuters World"), "center")
        self.assertEqual(lean_for_source("Unknown Source"), "unknown")

    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(lean_for_source(""), "unknown")
        self.assertEqual(lean_for_source("   "), "unknown")
        self.assertEqual(lean_for_source("Nürnberg News"), "unknown")
        self.assertEqual(lean_for_source("CNN — Breaking"), "center-left")


class TestFaviconEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(favicon_for_source(""), "")
        self.assertIn("nytimes.com", favicon_for_source("NY Times — Nürnberg"))
        self.assertIn("example.com", favicon_for_source("???"))


class TestColorForSourceEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(color_for_source(""), "#6b7280")
        self.assertEqual(color_for_source("   "), "#6b7280")
        self.assertEqual(color_for_source("Nürnberg CNN"), "#cc0000")


class TestSlugifyEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(slugify(""), "item")
        self.assertEqual(slugify("   "), "item")
        self.assertEqual(slugify("Nürnberg 2026!"), "n-rnberg-2026")
        self.assertEqual(slugify("🎉 Party"), "party")


class TestStripHtmlEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(strip_html(""), "")
        self.assertEqual(strip_html("   "), "")
        self.assertEqual(strip_html("<p>Grüße &amp; Welt</p>"), "Grüße & Welt")


class TestSummarizeTextEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(summarize_text(""), "")
        self.assertEqual(summarize_text("   "), "")
        self.assertEqual(
            summarize_text("Grüße aus Nürnberg! Schöner Tag."),
            "Grüße aus Nürnberg! Schöner Tag.",
        )


class TestFirstNonEmptyEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertEqual(first_non_empty(), "")
        self.assertEqual(first_non_empty(None, "", "   "), "")
        self.assertEqual(first_non_empty(None, "", "  Grüße  "), "Grüße")


class TestItemDatetimeEdgeCases(unittest.TestCase):
    def test_edge_cases_and_unicode(self) -> None:
        self.assertIsNone(item_datetime({"published_parsed": (2026, 13, 1, 0, 0, 0)}))
        self.assertIsNone(item_datetime({"published_parsed": "not-a-tuple"}))


if __name__ == "__main__":
    unittest.main()
