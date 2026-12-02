"""Scrapy spider: football news from the RSS feeds listed in config/settings.toml ([[news.rss]]).

RSS is published for automated readers; each feed's robots.txt allows it (Scrapy obeys robots.txt,
so a feed whose site later forbids it is skipped). Only the headline, summary, date and link are
kept. Each article remembers its feed (the source shown on the Team news page), the feed's language
(which word list scores it) and, for single-league feeds, the league. Teams are linked later by name
(backend/scraping/news_loader.py).
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import scrapy

from backend.core.settings import cfg

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def clean_text(value: str | None) -> str:
    """Feed text without HTML tags or entities ('&egrave;' -> 'è', '<p>…</p>' -> '…')."""
    text = html.unescape(html.unescape(value or ""))  # some feeds escape their entities twice
    return _SPACES.sub(" ", _TAGS.sub(" ", text)).strip()


def parse_date(value: str | None) -> str | None:
    """RFC 822 dates (RSS) or ISO 8601 (some feeds, Atom) -> ISO 8601 with a time zone (UTC if none given)."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).isoformat()


def parse_feed(xml_items: list[dict[str, str]], feed: str | dict[str, Any]) -> list[dict[str, Any]]:
    """Items as {title, description, link, guid, pubDate (or date/published/updated)} -> our article records.
    `feed` is the feed's settings entry (or just its name)."""
    info = feed if isinstance(feed, dict) else {"name": feed}
    name = info["name"]
    out = []
    for item in xml_items:
        title = clean_text(item.get("title"))
        when = parse_date(item.get("pubDate") or item.get("date") or item.get("published") or item.get("updated"))
        if not title or not when:
            continue
        link = (item.get("link") or "").strip() or None
        key = (item.get("guid") or "").strip() or link or title
        out.append({
            "id": f"{name}:{hashlib.sha1(key.encode()).hexdigest()[:20]}", "source": name,
            "league": info.get("league") or None, "language": info.get("language") or "en",
            "kind": info.get("kind") or "news", "team_hint": info.get("team") or None,
            "published": when, "headline": title, "summary": clean_text(item.get("description")) or None,
            "url": link, "teams": [], "players": [], "topics": [],
        })
    return out


FIELDS = ("title", "description", "link", "guid", "pubDate", "date", "published", "updated")


def atom_entry(node) -> dict[str, str | None]:
    """An Atom <entry> in the same shape as an RSS <item>."""
    link = node.xpath("link[@rel='alternate']/@href").get() or node.xpath("link/@href").get()
    return {"title": node.xpath("string(title)").get(),
            "description": node.xpath("string(summary)").get() or node.xpath("string(content)").get(),
            "link": link, "guid": node.xpath("string(id)").get(),
            "published": node.xpath("string(published)").get() or node.xpath("string(updated)").get()}


class RssNewsSpider(scrapy.Spider):
    name = "rss_news"
    custom_settings = {"DOWNLOAD_DELAY": cfg("scraper.download_delay_seconds"), "HTTPCACHE_ENABLED": False}

    async def start(self):
        for feed in cfg("news.rss"):
            yield scrapy.Request(feed["url"], callback=self.parse, cb_kwargs={"feed": dict(feed)})

    def parse(self, response, feed: dict[str, Any]):
        response.selector.remove_namespaces()
        items = [{field: node.xpath(f"string({field})").get() for field in FIELDS} for node in response.xpath("//item")]
        items += [atom_entry(node) for node in response.xpath("//entry")]  # Atom feeds (e.g. SB Nation)
        for article in parse_feed(items, feed):
            yield {"item_type": "news", "key": article["id"], "source_url": response.url, "data": article}
