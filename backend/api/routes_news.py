"""Team news page: latest scored articles and a 7-day news mood per team."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import func, literal_column, select, union_all

from backend.api import params
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import Competition, Match, NewsArticle, NewsMention, Team
from backend.scraping.news_loader import news_sources
from backend.scraping.news_mood import balanced_mood
from backend.team_scope import in_scope, scope_tiers, team_divisions

router = APIRouter(prefix="/api/news")


def _labels() -> dict[str, str]:
    return {source["name"]: source["label"] for source in news_sources()}


@router.get("/articles")
async def articles(league: str | None = None, team_id: int | None = None, injury: bool | None = None,
                   source: str | None = None, scope: str | None = None,
                   limit: int = Query(60, ge=1, le=300)) -> list[dict[str, Any]]:
    """Latest articles. league = about a club that plays in it now (or from that league's own feed);
    scope = only articles about at least one club in the scope ([teams.scopes])."""
    async with AsyncSessionFactory() as session:
        query = select(NewsArticle).order_by(NewsArticle.published_at.desc()).limit(limit)
        if source:
            query = query.where(NewsArticle.provider == source)
        if (league or scope_tiers(scope) is not None) and not team_id:
            known = await team_divisions(session)
            keep = [t for t, d in known.items() if in_scope(d, scope) and (not league or
                                                                           (d.current and d.league == league.upper()))]
            linked = NewsArticle.id.in_(select(NewsMention.article_id).where(NewsMention.team_id.in_(keep or [-1])))
            query = query.where(linked | (NewsArticle.league == league.upper()) if league else linked)
        if injury is not None:
            query = query.where(NewsArticle.injury == injury)
        if team_id:
            query = query.where(NewsArticle.id.in_(select(NewsMention.article_id).where(NewsMention.team_id == team_id)))
        rows = (await session.execute(query)).scalars().all()
        ids = [a.id for a in rows]
        mentions = (await session.execute(
            select(NewsMention.article_id, NewsMention.team_id, NewsMention.label, NewsMention.player_id,
                   NewsMention.status)
            .where(NewsMention.article_id.in_(ids)))).all() if ids else []
    tags: dict[int, dict[str, list]] = {}
    for article_id, team, label, player, status in mentions:
        entry = tags.setdefault(article_id, {"teams": [], "players": []})
        if player or team is None:
            entry["players"].append({"id": player, "name": label, "status": status})
        else:
            entry["teams"].append({"id": team, "name": label})
    labels = _labels()
    return [{"id": a.id, "source": a.provider, "source_label": labels.get(a.provider, a.provider),
             "league": a.league, "published_at": a.published_at, "headline": a.headline,
             "summary": a.summary, "url": a.url, "sentiment": a.sentiment, "injury": a.injury,
             "signals": a.signals, **tags.get(a.id, {"teams": [], "players": []})} for a in rows]


async def team_leagues(session) -> dict[int, str]:
    """Each team's current league = the competition of its most recent match (by date)."""
    sides = union_all(
        select(Match.home_team_id.label("team"), Match.competition_id, Match.match_date),
        select(Match.away_team_id.label("team"), Match.competition_id, Match.match_date),
    ).subquery()
    latest = (select(sides.c.team, Competition.code)
              .join(Competition, Competition.id == sides.c.competition_id)
              .distinct(sides.c.team)
              .order_by(sides.c.team, sides.c.match_date.desc(), literal_column("code")))
    return {int(team): code for team, code in (await session.execute(latest)).all()}


@router.get("/teams")
async def team_mood(league: str | None = None, days: int = Query(7, ge=1), scope: str | None = None) -> dict[str, Any]:
    params.days(days)
    """7-day news mood per club, for the clubs in the scope ([teams.scopes]), under the division each plays in now."""
    since = datetime.now(UTC) - timedelta(days=days)
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(
            select(NewsMention.team_id, Team.name, NewsArticle.provider, NewsMention.weight, NewsArticle.sentiment,
                   NewsArticle.injury)
            .join(NewsArticle, NewsArticle.id == NewsMention.article_id)
            .join(Team, Team.id == NewsMention.team_id)
            .where(NewsArticle.published_at >= since))).all()
        known = await team_divisions(session)
        total = (await session.execute(select(func.count()).select_from(NewsArticle))).scalar_one()
        oldest = (await session.execute(select(func.min(NewsArticle.published_at)))).scalar_one()
    # A team belongs to the league it plays in, not to the feed an article came from (a 2. Bundesliga
    # story can mention Chelsea).
    # Mood balanced across sources (no source can outvote the rest; fan sites and blogs count less).
    grouped: dict[int, dict[str, Any]] = {}
    for team_id, name, provider, weight, sentiment, injury in rows:
        entry = grouped.setdefault(int(team_id), {"name": name, "rows": []})
        entry["rows"].append((provider, weight, sentiment, float(injury)))
    teams = []
    for t, entry in grouped.items():
        division = known.get(t)
        if not in_scope(division, scope) or (league and (division is None or division.league != league.upper())):
            continue
        mood = balanced_mood(entry["rows"])
        teams.append({"team_id": t, "team": entry["name"], "league": division.league if division else None,
                      "weight": round(mood["volume"], 2),
                      "sentiment": None if mood["sentiment"] is None else round(mood["sentiment"], 3),
                      "injury_stories": round(mood["injury"], 2), "articles": len(entry["rows"]),
                      "sources": mood["sources"]})
    teams.sort(key=lambda r: (r["sentiment"] is None, -(r["sentiment"] or 0)))
    return {"days": days, "teams": teams, "total_articles": total, "collecting_since": oldest}


@router.get("/sources")
async def sources(days: int | None = Query(None, ge=1)) -> dict[str, Any]:
    """Every news source with how many articles it gave: in total, in the last `days` (default news.feature_days),
    how many of those were linked to one of our teams, and its newest article."""
    days = params.days(days or cfg("news.feature_days"))
    since = datetime.now(UTC) - timedelta(days=days)
    async with AsyncSessionFactory() as session:
        recent = NewsArticle.published_at >= since
        rows = (await session.execute(
            select(NewsArticle.provider, func.count(), func.count().filter(recent), func.max(NewsArticle.published_at))
            .group_by(NewsArticle.provider))).all()
        linked = dict((await session.execute(
            select(NewsArticle.provider, func.count(func.distinct(NewsArticle.id)))
            .join(NewsMention, NewsMention.article_id == NewsArticle.id)
            .where(recent, NewsMention.team_id.is_not(None)).group_by(NewsArticle.provider))).all())
    counts = {provider: (total, last, newest) for provider, total, last, newest in rows}
    out = []
    for source in news_sources():  # sources in settings, in their order, even before their first article
        total, last, newest = counts.pop(source["name"], (0, 0, None))
        out.append({"source": source["name"], "label": source["label"], "language": source.get("language"),
                    "kind": source.get("kind") or "news", "team": source.get("team") or None,
                    "country": source.get("country"), "league": source.get("league") or None,
                    "articles": total, "recent": last, "linked_recent": linked.get(source["name"], 0),
                    "latest": newest, "configured": True})
    for provider, (total, last, newest) in counts.items():  # removed from settings, articles kept
        out.append({"source": provider, "label": provider, "language": None, "kind": None, "team": None,
                    "country": None, "league": None,
                    "articles": total, "recent": last, "linked_recent": linked.get(provider, 0), "latest": newest,
                    "configured": False})
    kinds = {k: v["label"] for k, v in cfg("news.source_kinds").items()}
    return {"days": days, "sources": out, "kinds": kinds}
