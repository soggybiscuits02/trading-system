"""Opt-in, allowlisted RSS/Atom intake for research literature.

Only administrator-approved HTTPS hosts are fetched. Redirects, proxy
inheritance, non-HTTPS URLs, unbounded responses and XML DTD/entity expansion
are rejected. Feed entries become immutable, explicitly low-tier source
records; they are evidence candidates, not verified findings.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx

from . import db
from .components import source_collector
from .config import get_settings
from .contracts import SourceIn

__all__ = [
    "FeedEntry",
    "FeedInputError",
    "FeedPollResult",
    "allowed_feed_hosts",
    "list_feeds",
    "parse_feed",
    "poll_due",
    "register_feed",
    "run_worker",
    "set_feed_enabled",
]

logger = logging.getLogger("layer1.literature")
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 500
MAX_SUMMARY_CHARS = 32_000
LEASE_SECONDS = 60


class FeedInputError(ValueError):
    """A feed registration or response violates the intake contract."""


class FeedHTTPError(FeedInputError):
    """An HTTP response status other than 200 or 304."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"feed HTTP status {status_code}")


@dataclass(frozen=True, slots=True)
class FeedEntry:
    title: str
    url: str
    author: str | None
    published_at: datetime | None
    summary: str
    entry_sha256: str


@dataclass(frozen=True, slots=True)
class FeedPollResult:
    feed_id: str
    outcome: str
    http_status: int | None
    entries_seen: int = 0
    entries_added: int = 0
    error_code: str | None = None


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        clean = data.strip()
        if clean:
            self.parts.append(clean)


def _plain_text(value: str) -> str:
    parser = _PlainText()
    parser.feed(value)
    parser.close()
    return re.sub(r"\s+", " ", html.unescape(" ".join(parser.parts))).strip()


def allowed_feed_hosts() -> frozenset[str]:
    """Exact host allowlist from deployment configuration; empty disables fetches."""
    raw = get_settings().literature_feed_allowlist
    return frozenset(item.strip().lower().rstrip(".") for item in raw.split(",") if item.strip())


def _validate_feed_url(url: str, hosts: frozenset[str]) -> tuple[str, str]:
    candidate = (url or "").strip()
    if not candidate or len(candidate) > 2048:
        raise FeedInputError("feed_url must be non-empty and at most 2048 characters")
    try:
        parts = urlsplit(candidate)
        hostname = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError as exc:
        raise FeedInputError("feed_url is malformed") from exc
    if parts.scheme.lower() != "https" or not hostname:
        raise FeedInputError("feed_url must be an absolute HTTPS URL")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise FeedInputError("feed_url must not contain credentials or a fragment")
    if port not in (None, 443):
        raise FeedInputError("feed_url may use only the default HTTPS port")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise FeedInputError("feed_url must use an allowlisted DNS hostname, not an IP literal")
    if hostname not in hosts:
        raise FeedInputError(
            f"feed host {hostname!r} is not in the configured exact-host allowlist"
        )
    normalized = urlunsplit(("https", hostname, parts.path or "/", parts.query, ""))
    return normalized, hostname


def register_feed(
    feed_url: str,
    label: str,
    *,
    poll_interval_seconds: int = 3600,
) -> dict:
    """Register/update an allowlisted HTTPS RSS/Atom source."""
    hosts = allowed_feed_hosts()
    if not hosts:
        raise FeedInputError(
            "literature polling is disabled: configure L1_LITERATURE_FEED_ALLOWLIST"
        )
    url, hostname = _validate_feed_url(feed_url, hosts)
    label = (label or "").strip()
    if not label or len(label) > 200:
        raise FeedInputError("feed label must be 1..200 characters")
    if (
        isinstance(poll_interval_seconds, bool)
        or not isinstance(poll_interval_seconds, int)
        or not 60 <= poll_interval_seconds <= 86_400
    ):
        raise FeedInputError("poll_interval_seconds must be an integer in 60..86400")

    with db.tx() as cur:
        cur.execute(
            """
            INSERT INTO literature_feeds
                (feed_id, feed_url, hostname, label, poll_interval_seconds)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (feed_url) DO NOTHING
            RETURNING feed_id
            """,
            (f"FEED_{uuid4().hex}", url, hostname, label, poll_interval_seconds),
        )
        inserted = cur.fetchone()
        if inserted is not None:
            feed_id = inserted["feed_id"]
        else:
            cur.execute(
                """
                UPDATE literature_feeds
                   SET label = %s, poll_interval_seconds = %s, enabled = TRUE,
                       next_poll_at = LEAST(next_poll_at, now()), updated_at = now()
                 WHERE feed_url = %s
                RETURNING feed_id
                """,
                (label, poll_interval_seconds, url),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("feed registration conflict vanished")
            feed_id = row["feed_id"]
        cur.execute(
            """
            SELECT feed_id, feed_url, hostname, label, enabled,
                   poll_interval_seconds, next_poll_at, last_success_at,
                   last_attempt_at, last_http_status, consecutive_failures,
                   last_error_code, created_at, updated_at
            FROM literature_feeds WHERE feed_id = %s
            """,
            (feed_id,),
        )
        return dict(cur.fetchone())


def set_feed_enabled(feed_id: str, enabled: bool) -> dict:
    """Pause or resume a feed without losing its cursor or failure history."""
    if not feed_id or len(feed_id) > 128:
        raise FeedInputError("feed_id is required")
    with db.tx() as cur:
        cur.execute(
            """
            UPDATE literature_feeds
               SET enabled = %s,
                   next_poll_at = CASE WHEN %s THEN LEAST(next_poll_at, now()) ELSE next_poll_at END,
                   updated_at = now()
             WHERE feed_id = %s
            RETURNING feed_id, feed_url, hostname, label, enabled,
                      poll_interval_seconds, next_poll_at, last_success_at,
                      last_attempt_at, last_http_status, consecutive_failures,
                      last_error_code, created_at, updated_at
            """,
            (enabled, enabled, feed_id),
        )
        row = cur.fetchone()
    if row is None:
        raise FeedInputError(f"unknown feed_id {feed_id!r}")
    return dict(row)


def list_feeds(limit: int = 100) -> list[dict]:
    capped = max(1, min(int(limit), 500))
    with db.tx() as cur:
        cur.execute(
            """
            SELECT feed_id, feed_url, hostname, label, enabled,
                   poll_interval_seconds, next_poll_at, last_success_at,
                   last_attempt_at, last_http_status, consecutive_failures,
                   last_error_code, created_at, updated_at
            FROM literature_feeds ORDER BY created_at DESC, feed_id DESC LIMIT %s
            """,
            (capped,),
        )
        return [dict(row) for row in cur.fetchall()]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element: ET.Element, *names: str) -> str | None:
    names_set = {name.lower() for name in names}
    for child in element.iter():
        if child is element or _local_name(child.tag) not in names_set:
            continue
        text = " ".join(part.strip() for part in child.itertext() if part.strip())
        if text:
            return text[:MAX_SUMMARY_CHARS]
    return None


def _entry_url(element: ET.Element, atom: bool) -> str | None:
    candidates: list[tuple[str, str]] = []
    for child in element:
        if _local_name(child.tag) != "link":
            continue
        if atom:
            rel = child.attrib.get("rel", "alternate")
            href = child.attrib.get("href", "").strip()
            if href:
                candidates.append((rel, href))
        elif child.text and child.text.strip():
            return child.text.strip()
    if atom:
        return next((href for rel, href in candidates if rel == "alternate"), None) or next(
            (href for rel, href in candidates if rel == "self"), None
        )
    return None


def _canonical_item_url(value: str | None) -> str:
    if not value or len(value) > 2048:
        raise FeedInputError("feed entry has no usable absolute URL")
    try:
        parts = urlsplit(value.strip())
        hostname = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme.lower() not in ("http", "https") or not hostname:
            raise ValueError
        if parts.username is not None or parts.password is not None:
            raise ValueError
        if parts.port not in (None, 80, 443):
            raise ValueError
    except ValueError as exc:
        raise FeedInputError("feed entry URL is malformed") from exc
    return urlunsplit((parts.scheme.lower(), hostname, parts.path or "/", parts.query, ""))


def _published(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value.strip())
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def parse_feed(payload: bytes) -> list[FeedEntry]:
    """Parse a bounded RSS 2.x or Atom document without external entities."""
    if not payload or len(payload) > MAX_FEED_BYTES:
        raise FeedInputError(f"feed response must be between 1 and {MAX_FEED_BYTES} bytes")
    upper = payload.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise FeedInputError("feed XML may not declare a DTD or entities")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise FeedInputError("feed response is not well-formed XML") from exc

    atom_entries = [element for element in root.iter() if _local_name(element.tag) == "entry"]
    rss_items = [element for element in root.iter() if _local_name(element.tag) == "item"]
    is_atom = bool(atom_entries)
    candidates = atom_entries if is_atom else rss_items
    if not candidates:
        raise FeedInputError("feed contains no RSS item or Atom entry elements")
    if len(candidates) > MAX_ENTRIES:
        raise FeedInputError(f"feed exceeds the {MAX_ENTRIES}-entry per-poll limit")

    entries: list[FeedEntry] = []
    for element in candidates:
        title_raw = _child_text(element, "title")
        title = _plain_text(title_raw or "")[:500]
        url = _canonical_item_url(_entry_url(element, is_atom))
        if not title:
            raise FeedInputError("feed entry title is empty")
        author = (
            _child_text(element, "name") if is_atom else _child_text(element, "creator", "author")
        )
        author = _plain_text(author or "")[:300] or None
        published_raw = _child_text(element, "published", "updated", "pubdate", "date")
        published = _published(published_raw)
        summary_raw = _child_text(element, "summary", "content", "description", "encoded") or ""
        summary = _plain_text(summary_raw)[:MAX_SUMMARY_CHARS]
        body = f"Title: {title}\n" + (f"Summary: {summary}\n" if summary else "")
        if published is not None:
            body += f"Published at: {published.isoformat()}\n"
        body += f"Source URL: {url}\n\n" + (
            "Feed metadata is unverified source material. Its presence is not evidence of truth."
        )
        entry_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        entries.append(FeedEntry(title, url, author, published, body, entry_hash))
    return entries


def _claim_one() -> dict | None:
    token = uuid4().hex
    with db.tx() as cur:
        cur.execute(
            """
            WITH candidate AS (
                SELECT feed_id
                FROM literature_feeds
                WHERE enabled AND next_poll_at <= now()
                  AND (lease_until IS NULL OR lease_until < now())
                ORDER BY next_poll_at, feed_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE literature_feeds f
               SET lease_token = %s,
                   lease_until = now() + (%s * interval '1 second'),
                   last_attempt_at = now(), updated_at = now()
              FROM candidate c
             WHERE f.feed_id = c.feed_id
            RETURNING f.feed_id, f.feed_url, f.hostname, f.label,
                      f.poll_interval_seconds, f.etag, f.last_modified,
                      f.consecutive_failures
            """,
            (token, LEASE_SECONDS),
        )
        row = cur.fetchone()
    return {**dict(row), "lease_token": token} if row else None


def _request_feed(feed: dict) -> tuple[int, bytes, str | None, str | None]:
    hosts = allowed_feed_hosts()
    normalized, host = _validate_feed_url(feed["feed_url"], hosts)
    if host != feed["hostname"]:
        raise FeedInputError("feed hostname no longer matches its registered host")
    headers = {
        "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml",
        "User-Agent": "TradingResearch-L1/1.0 (allowlisted literature intake)",
    }
    if feed.get("etag"):
        headers["If-None-Match"] = feed["etag"]
    if feed.get("last_modified"):
        headers["If-Modified-Since"] = feed["last_modified"]

    timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
    with (
        httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            verify=True,
            headers=headers,
        ) as client,
        client.stream("GET", normalized) as response,
    ):
        if response.status_code == 304:
            return 304, b"", response.headers.get("etag"), response.headers.get("last-modified")
        if response.status_code != 200:
            raise FeedHTTPError(response.status_code)
        content_type = response.headers.get("content-type", "").lower()
        if "xml" not in content_type and "+xml" not in content_type:
            raise FeedInputError("feed response Content-Type is not XML")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > MAX_FEED_BYTES:
                raise FeedInputError(f"feed response exceeds {MAX_FEED_BYTES} bytes")
            chunks.append(chunk)
        return (
            200,
            b"".join(chunks),
            response.headers.get("etag"),
            response.headers.get("last-modified"),
        )


def _finish_poll(
    feed: dict,
    *,
    http_status: int | None,
    success: bool,
    etag: str | None = None,
    last_modified: str | None = None,
    error_code: str | None = None,
) -> None:
    with db.tx() as cur:
        if success:
            cur.execute(
                """
                UPDATE literature_feeds
                   SET next_poll_at = now() + (poll_interval_seconds * interval '1 second'),
                       last_success_at = now(), last_http_status = %s,
                       etag = COALESCE(%s, etag),
                       last_modified = COALESCE(%s, last_modified),
                       consecutive_failures = 0, last_error_code = NULL,
                       lease_token = NULL, lease_until = NULL, updated_at = now()
                 WHERE feed_id = %s AND lease_token = %s
                """,
                (http_status, etag, last_modified, feed["feed_id"], feed["lease_token"]),
            )
        else:
            failures = min(int(feed["consecutive_failures"]) + 1, 12)
            backoff_s = min(
                max(int(feed["poll_interval_seconds"]), 60) * (2 ** min(failures - 1, 8)), 21_600
            )
            cur.execute(
                """
                UPDATE literature_feeds
                   SET next_poll_at = now() + (%s * interval '1 second'),
                       last_http_status = %s, consecutive_failures = %s,
                       last_error_code = %s,
                       lease_token = NULL, lease_until = NULL, updated_at = now()
                 WHERE feed_id = %s AND lease_token = %s
                """,
                (
                    backoff_s,
                    http_status,
                    failures,
                    (error_code or "feed_error")[:100],
                    feed["feed_id"],
                    feed["lease_token"],
                ),
            )


def _poll_claimed(feed: dict) -> FeedPollResult:
    status_code: int | None = None
    try:
        status_code, payload, etag, last_modified = _request_feed(feed)
        if status_code == 304:
            _finish_poll(
                feed,
                http_status=status_code,
                success=True,
                etag=etag,
                last_modified=last_modified,
            )
            return FeedPollResult(feed["feed_id"], "not_modified", status_code)

        entries = parse_feed(payload)
        added = 0
        for entry in entries:
            source = source_collector.collect(
                SourceIn(
                    source_type="article",
                    title=entry.title,
                    author=entry.author,
                    url=entry.url,
                    content=entry.summary,
                    date=entry.published_at or datetime.now(UTC),
                    tier=3,
                )
            )
            with db.tx() as cur:
                cur.execute(
                    """
                    INSERT INTO literature_items
                        (item_id, feed_id, canonical_url, source_id, title,
                         author, published_at, summary_sha256)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (feed_id, canonical_url, summary_sha256) DO NOTHING
                    """,
                    (
                        f"ITEM_{uuid4().hex}",
                        feed["feed_id"],
                        entry.url,
                        source.source_id,
                        entry.title,
                        entry.author,
                        entry.published_at,
                        entry.entry_sha256,
                    ),
                )
                added += max(cur.rowcount, 0)
        _finish_poll(
            feed,
            http_status=status_code,
            success=True,
            etag=etag,
            last_modified=last_modified,
        )
        return FeedPollResult(feed["feed_id"], "success", status_code, len(entries), added)
    # Any operational/persistence failure must release the lease with a
    # durable error code rather than leaving a feed permanently claimed.
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, FeedHTTPError):
            status_code = exc.status_code
        code = type(exc).__name__
        # Error bodies and URLs are intentionally not logged or returned; feed
        # text and query strings may contain sensitive/untrusted material.
        _finish_poll(feed, http_status=status_code, success=False, error_code=code)
        return FeedPollResult(feed["feed_id"], "failed", status_code, error_code=code)


def poll_due(max_feeds: int | None = None) -> list[FeedPollResult]:
    """Claim and poll up to the configured number of due feeds."""
    configured = get_settings().literature_max_feeds_per_cycle
    cap = configured if max_feeds is None else max(1, min(int(max_feeds), configured))
    results: list[FeedPollResult] = []
    for _ in range(cap):
        feed = _claim_one()
        if feed is None:
            break
        results.append(_poll_claimed(feed))
    return results


async def run_worker() -> None:
    """Poll due literature feeds until cancelled by the API lifespan."""
    settings = get_settings()
    if not allowed_feed_hosts():
        logger.info("literature poller disabled: no exact host allowlist configured")
        return
    while True:
        try:
            results = await asyncio.to_thread(poll_due)
            for result in results:
                if result.outcome == "failed":
                    logger.warning(
                        "literature feed poll failed feed_id=%s code=%s",
                        result.feed_id,
                        result.error_code,
                    )
                else:
                    logger.info(
                        "literature feed poll outcome=%s feed_id=%s entries_seen=%d entries_added=%d",
                        result.outcome,
                        result.feed_id,
                        result.entries_seen,
                        result.entries_added,
                    )
        except Exception as exc:  # noqa: BLE001 - keep the background worker alive
            logger.warning("literature polling cycle failed (%s)", type(exc).__name__)
        await asyncio.sleep(settings.literature_poll_interval_s)
