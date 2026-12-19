"""Pure security and parsing tests for scheduled RSS/Atom intake."""

from __future__ import annotations

import pytest

from layer1.literature import FeedInputError, _validate_feed_url, parse_feed


def test_feed_url_requires_exact_allowlisted_https_host():
    normalized, hostname = _validate_feed_url(
        "https://FEEDS.Example.org/research?limit=20",
        frozenset({"feeds.example.org"}),
    )
    assert normalized == "https://feeds.example.org/research?limit=20"
    assert hostname == "feeds.example.org"


@pytest.mark.parametrize(
    "url",
    [
        "http://feeds.example.org/rss",
        "https://unlisted.example.org/rss",
        "https://127.0.0.1/private",
        "https://feeds.example.org:8443/rss",
        "https://user:pass@feeds.example.org/rss",
        "https://feeds.example.org/rss#fragment",
    ],
)
def test_feed_url_rejects_unsafe_targets(url):
    with pytest.raises(FeedInputError):
        _validate_feed_url(url, frozenset({"feeds.example.org"}))


def test_rss_entry_becomes_bounded_plain_text_with_provenance_hash():
    payload = b"""<?xml version='1.0'?>
    <rss version='2.0'><channel><item>
      <title>Market structure paper</title>
      <link>https://journals.example.org/paper/1#abstract</link>
      <author>Researcher</author>
      <pubDate>Wed, 01 Jan 2025 00:00:00 GMT</pubDate>
      <description>&lt;p&gt;A finding about &lt;b&gt;liquidity&lt;/b&gt;.&lt;/p&gt;</description>
    </item></channel></rss>"""

    entries = parse_feed(payload)

    assert len(entries) == 1
    assert entries[0].title == "Market structure paper"
    assert entries[0].url == "https://journals.example.org/paper/1"
    assert entries[0].author == "Researcher"
    assert "liquidity" in entries[0].summary
    assert "&lt;" not in entries[0].summary
    assert len(entries[0].entry_sha256) == 64


def test_atom_feed_uses_alternate_link_and_handles_missing_publish_time():
    payload = b"""<feed xmlns='http://www.w3.org/2005/Atom'>
      <entry><title>New preprint</title>
        <link rel='self' href='https://feeds.example.org/id/1'/>
        <link rel='alternate' href='https://papers.example.org/1'/>
        <author><name>Author</name></author><summary>Abstract text</summary>
      </entry>
    </feed>"""

    entries = parse_feed(payload)

    assert entries[0].url == "https://papers.example.org/1"
    assert entries[0].published_at is None


def test_xml_dtd_entities_and_non_feed_documents_are_rejected():
    with pytest.raises(FeedInputError, match="DTD or entities"):
        parse_feed(b"<!DOCTYPE rss [<!ENTITY x 'bad'>]><rss><channel/></rss>")
    with pytest.raises(FeedInputError, match="no RSS item or Atom entry"):
        parse_feed(b"<html><body>not a feed</body></html>")
