"""Load scraped news (ESPN and RSS feeds) into news_articles / news_mentions, scored by news_analysis.

ESPN articles carry ESPN's own team/player tags. RSS articles are linked to teams by name: every
name we know for a team (ours plus provider labels), skipping ambiguous words from settings; a fan site
or local paper about one club (`team` in its feed settings) is always linked to that club.
Then the players of the linked teams named in the article are linked too, with what it says about
their availability (backend/scraping/news_players.py).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    NewsArticle,
    NewsMention,
    Player,
    PlayerTeam,
    ProviderEntityMapping,
    ScrapedItem,
    Team,
)
from backend.identity.normalization import normalize_for_comparison
from backend.scraping.news_analysis import analyse
from backend.scraping.news_players import players_in_text

SPIDERS = ("espn_news", "rss_news")
PROVIDER = "espn"


def story_key(url: str | None) -> str | None:
    """A link without scheme, fragment, trailing slash or tracking parameters (news.tracking_params prefixes):
    one story = one key ('https://www.bbc.co.uk/sport/football/123?at_medium=RSS' and '...123#comments' are the
    same story; 'clip?id=1' and 'clip?id=2' are not)."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    tracking = tuple(cfg("news.tracking_params"))
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith(tracking)])
    key = f"{parts.netloc.lower()}{parts.path.rstrip('/')}" + (f"?{query}" if query else "")
    return key or None


def news_sources() -> list[dict[str, Any]]:
    """Every news source: ESPN's feed and each RSS feed (name, label, language, country, league, url)."""
    espn = dict(cfg("news.espn_source"))
    return [{**espn, "url": cfg("scraper.espn.feed_url")}, *(dict(feed) for feed in cfg("news.rss"))]


async def _mapping(session: AsyncSession, entity_type: str) -> dict[str, int]:
    rows = (await session.execute(
        select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.provider_name == PROVIDER, ProviderEntityMapping.entity_type == entity_type,
            ProviderEntityMapping.canonical_id.is_not(None))
    )).all()
    return {str(k): int(v) for k, v in rows}


def _alias(name: str) -> str | None:
    """A searchable form of a team name, or None if it would be ambiguous."""
    ambiguous = set(cfg("news.team_names.ambiguous"))
    strip = set(cfg("news.team_names.strip_words"))
    tokens = [t for t in normalize_for_comparison(name).split() if t]
    while len(tokens) > 1 and tokens[-1] in strip:
        tokens.pop()
    while len(tokens) > 1 and tokens[0] in strip:
        tokens.pop(0)
    alias = " ".join(tokens)
    if len(alias) < cfg("news.team_names.min_alias_length") or (len(tokens) == 1 and alias in ambiguous):
        return None
    return alias


async def team_aliases(session: AsyncSession) -> dict[str, int]:
    """alias -> team id, from our team names and every provider's label for the team.
    An alias that points to two different teams is dropped."""
    names = list((await session.execute(select(Team.name, Team.id))).all())
    names += list((await session.execute(
        select(ProviderEntityMapping.provider_label, ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.entity_type == "team", ProviderEntityMapping.canonical_id.is_not(None),
            ProviderEntityMapping.provider_label.is_not(None))
    )).all())
    found: dict[str, set[int]] = {}
    for name, team_id in names:
        alias = _alias(name or "")
        if alias:
            found.setdefault(alias, set()).add(int(team_id))
    aliases = {alias: ids.pop() for alias, ids in found.items() if len(ids) == 1}
    # Nicknames from settings point at a team through one of its known names.
    for nickname, team_name in cfg("news.team_names.nicknames").items():
        target = _alias(team_name) or normalize_for_comparison(team_name)
        if target in aliases:
            aliases[normalize_for_comparison(nickname)] = aliases[target]
    return aliases


def teams_in_text(text: str, aliases: dict[str, int]) -> list[tuple[int, str]]:
    """Teams named in `text` (longest names first, so 'manchester united' wins over a shorter overlap)."""
    haystack = f" {normalize_for_comparison(text)} "
    found: dict[int, str] = {}
    for alias in sorted(aliases, key=len, reverse=True):
        if f" {alias} " in haystack and aliases[alias] not in found:
            found[aliases[alias]] = alias
            haystack = haystack.replace(f" {alias} ", " ")
    return list(found.items())


async def current_squads(session: AsyncSession) -> dict[int, dict[int, str]]:
    """team id -> {player id: name} for every current player: the player-to-club map (player_teams, built with
    the Players page: latest lineup checked against squad lists, so new signings sit at their new club).
    Before that map exists: each player under the team he last played for within news.availability.squad_days."""
    mapped = (await session.execute(
        select(PlayerTeam.player_id, PlayerTeam.team_id, Player.name).join(Player, Player.id == PlayerTeam.player_id)
        .where(PlayerTeam.current))).all()
    if mapped:
        squads: dict[int, dict[int, str]] = {}
        for player_id, team_id, name in mapped:
            squads.setdefault(int(team_id), {})[int(player_id)] = name
        return squads
    since = datetime.now(UTC).date() - timedelta(days=cfg("news.availability.squad_days"))
    rows = (await session.execute(text("""
        SELECT DISTINCT ON (mp.player_id) mp.player_id, mp.team_id, p.name
        FROM match_players mp JOIN matches m ON m.id = mp.match_id JOIN players p ON p.id = mp.player_id
        WHERE m.match_date >= :since
        ORDER BY mp.player_id, m.match_date DESC
    """), {"since": since})).all()
    squads: dict[int, dict[int, str]] = {}
    for player_id, team_id, name in rows:
        squads.setdefault(int(team_id), {})[int(player_id)] = name
    return squads


def player_rows(article_id: int, headline: str, summary: str | None, language: str, team_ids: set[int],
                squads: dict[int, dict[int, str]], tagged: dict[int, str]) -> list[dict[str, Any]]:
    """Mention rows for the players an article names (players of its teams found in the text, plus the
    provider's own player tags), each with its availability status (or None)."""
    found = players_in_text(headline, summary, {t: squads[t] for t in team_ids if t in squads}, language)
    rows = {f.player_id: {"article_id": article_id, "team_id": None, "player_id": f.player_id,
                          "provider_team_id": None, "label": f.name[:160], "weight": 0.0, "status": f.status}
            for f in found}
    for player_id, label in tagged.items():
        rows.setdefault(player_id, {"article_id": article_id, "team_id": None, "player_id": player_id,
                                    "provider_team_id": None, "label": label[:160], "weight": 0.0, "status": None})
    return list(rows.values())


async def relink_players(session: AsyncSession, days: int | None = None) -> dict[str, int]:
    """Find players again in stored articles (e.g. after the squads or the phrase lists changed).
    Only articles from the last `days` (default news.availability.squad_days)."""
    since = datetime.now(UTC) - timedelta(days=days or cfg("news.availability.squad_days"))
    squads = await current_squads(session)
    languages = {source["name"]: source["language"] for source in news_sources()}
    articles = (await session.execute(select(NewsArticle).where(NewsArticle.published_at >= since))).scalars().all()
    mentions = (await session.execute(
        select(NewsMention.article_id, NewsMention.team_id, NewsMention.player_id, NewsMention.label)
        .join(NewsArticle, NewsArticle.id == NewsMention.article_id).where(NewsArticle.published_at >= since))).all()
    teams_of: dict[int, set[int]] = {}
    tags_of: dict[int, dict[int, str]] = {}
    for article_id, team_id, player_id, label in mentions:
        if team_id is not None:
            teams_of.setdefault(article_id, set()).add(int(team_id))
        elif player_id is not None:
            tags_of.setdefault(article_id, {})[int(player_id)] = label
    linked = with_status = 0
    for a in articles:
        language = (a.signals or {}).get("language") or languages.get(a.provider, "en")
        tagged = tags_of.get(a.id, {}) if a.provider == PROVIDER else {}  # ESPN's own player tags are kept
        rows = player_rows(a.id, a.headline, a.summary, language, teams_of.get(a.id, set()), squads, tagged)
        await session.execute(delete(NewsMention).where(NewsMention.article_id == a.id,
                                                        NewsMention.player_id.is_not(None)))
        if rows:
            await session.execute(insert(NewsMention).values(rows))
        linked += len(rows)
        with_status += sum(1 for r in rows if r["status"])
    return {"articles": len(articles), "player_links": linked, "with_status": with_status}


NEWS_LOADER_LOCK = 734_222  # Postgres advisory lock: only one news loader at a time (ESPN's is 734_221)


async def load_news(session: AsyncSession) -> dict[str, Any]:
    """Link waiting news items. Both news spiders finish within seconds of each other and each starts a load: the
    second waits for the first to commit, then loads what is still waiting (code review D9), instead of both storing
    the same stories or deadlocking."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_LOADER_LOCK})
    teams = await _mapping(session, "team")
    players = await _mapping(session, "player")
    aliases = await team_aliases(session)
    squads = await current_squads(session)
    languages = {source["name"]: source["language"] for source in news_sources()}
    items = (await session.execute(
        select(ScrapedItem).where(ScrapedItem.spider.in_(SPIDERS), ScrapedItem.item_type == "news",
                                  ScrapedItem.loaded_at.is_(None))
    )).scalars().all()
    # The same story often comes through two feeds of one outlet (e.g. BBC's general and Premier League
    # feeds): it is stored once, under the feed that brought it first, so team mood doesn't count it twice.
    owner = {story_key(url): provider for url, provider in (await session.execute(
        select(NewsArticle.url, NewsArticle.provider).where(NewsArticle.url.is_not(None))
        .order_by(NewsArticle.id.desc()))).all()}
    loaded = linked = skipped = 0
    for item in items:
        a = item.data
        source, key = a.get("source", PROVIDER), story_key(a.get("url"))
        if key and owner.setdefault(key, source) != source:
            item.loaded_at = datetime.now(UTC)
            skipped += 1
            continue
        language = a.get("language") or languages.get(source, "en")
        scored = analyse(a["headline"], a.get("summary"), language)
        values = {
            "provider": a.get("source", PROVIDER), "external_id": a["id"], "league": a.get("league"),
            "published_at": datetime.fromisoformat(a["published"].replace("Z", "+00:00")),
            "headline": a["headline"], "summary": a.get("summary"), "url": a.get("url"),
            "topics": a.get("topics") or [], **scored,
        }
        statement = insert(NewsArticle).values(**values)
        article_id = (await session.execute(statement.on_conflict_do_update(
            constraint="uq_news_articles_provider_id",
            set_={k: statement.excluded[k] for k in values if k not in ("provider", "external_id")},
        ).returning(NewsArticle.id))).scalar_one()
        await session.execute(delete(NewsMention).where(NewsMention.article_id == article_id))
        article_teams = a.get("teams") or []
        named: list[tuple[int, str]] = []
        if not article_teams:  # RSS: find teams by name
            named = teams_in_text(f"{a['headline']} {a.get('summary') or ''}", aliases)
            hint = _alias(a["team_hint"]) if a.get("team_hint") else None
            if hint in aliases and aliases[hint] not in {t for t, _ in named}:
                named.append((aliases[hint], hint))  # a fan site's own club, even when it says "the Reds"
        weight = 1.0 / max(1, len(article_teams) or len(named))  # a story about two clubs counts half for each
        rows = [{"article_id": article_id, "team_id": teams.get(t["id"]), "player_id": None,
                 "provider_team_id": t["id"], "label": t["name"][:160] or t["id"], "weight": weight}
                for t in article_teams]
        rows += [{"article_id": article_id, "team_id": team_id, "player_id": None, "provider_team_id": None,
                  "label": alias[:160], "weight": weight} for team_id, alias in named]
        team_ids = {r["team_id"] for r in rows if r["team_id"]}
        tagged = {players[p["id"]]: p["name"] or p["id"] for p in a.get("players") or [] if p["id"] in players}
        rows = [{**r, "status": None} for r in rows]
        rows += player_rows(article_id, a["headline"], a.get("summary"), language, team_ids, squads, tagged)
        if rows:
            await session.execute(insert(NewsMention).values(rows))
        linked += sum(1 for r in rows if r["team_id"])
        item.loaded_at = datetime.now(UTC)
        loaded += 1
    return {"news_loaded": loaded, "team_links": linked, "same_story_other_feed": skipped}
