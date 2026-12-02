"""The news part of a match analysis: what the news says about both teams before this match.

For one match, from every news source (outlets, local papers, fan sites, blogs, fantasy/team-news
sites, ESPN) published before kickoff:
  * availability: players of each team the news reports out, doubtful or back (latest report wins),
    with how much each one matters (with/without impact, minutes this season) and the headline it
    came from. Out = 1, doubtful = news.availability.doubt_weight: the same numbers the models get as
    news_out_n / news_out_impact;
  * mood per team, balanced across sources (backend/scraping/news_mood.py), with how many articles and
    sources it rests on, and manager / transfer talk;
  * stories about BOTH teams (previews, team news for this fixture);
  * a short verdict: which side the news favours and why (fewer important absences, better mood).
For a finished match everything stops at kickoff, so it shows what was known before the game.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select

from backend.core.settings import cfg
from backend.database.models import Match, NewsArticle, NewsMention, Team
from backend.scraping.news_loader import news_sources
from backend.scraping.news_mood import balanced_mood

STATUS_LABEL = {"out": "Out", "doubt": "Doubtful", "back": "Back"}


def cutoff_for(match_date: date, kickoff_at: datetime | None, now: datetime) -> datetime:
    """News up to kickoff (or the start of the match day if the kickoff time is unknown), never after now."""
    kickoff = kickoff_at or datetime.combine(match_date, time.min, tzinfo=UTC)
    if kickoff.tzinfo is None:
        kickoff = kickoff.replace(tzinfo=UTC)
    return min(kickoff, now)


def mood_label(value: float | None) -> str | None:
    if value is None:
        return None
    if value > cfg("news.mood_positive_above"):
        return "good"
    return "bad" if value < cfg("news.mood_negative_below") else "neutral"


def absence(players: list[dict[str, Any]]) -> tuple[float, float]:
    """(players reported out, the impact the team loses): out counts 1, doubtful news.availability.doubt_weight;
    only positive impact ratings count (losing a player rated below zero is no loss)."""
    doubt = cfg("news.availability.doubt_weight")
    n = impact = 0.0
    for p in players:
        w = 1.0 if p["status"] == "out" else doubt if p["status"] == "doubt" else 0.0
        n += w
        impact += w * max(p.get("impact") or 0.0, 0.0)  # only what the team loses
    return round(n, 2), round(impact, 3)


def summary(team: str, side: dict[str, Any]) -> str:
    """One plain sentence about a team's news."""
    out = [p["name"] for p in side["reported"] if p["status"] == "out"]
    doubt = [p["name"] for p in side["reported"] if p["status"] == "doubt"]
    back = [p["name"] for p in side["reported"] if p["status"] == "back"]
    parts = []
    if out:
        parts.append(f"{len(out)} reported out ({', '.join(out[:3])}{'…' if len(out) > 3 else ''})")
    if doubt:
        parts.append(f"{len(doubt)} doubtful ({', '.join(doubt[:3])}{'…' if len(doubt) > 3 else ''})")
    if back:
        parts.append(f"{', '.join(back[:3])} back")
    if not parts:
        parts.append("no absences reported")
    text = f"{team}: {'; '.join(parts)}."
    if side["articles"]:
        label = {"good": "positive", "bad": "negative", "neutral": "mixed"}.get(side["mood_label"] or "", "unclear")
        text += f" News mood {label} from {side['articles']} articles across {side['sources']} sources."
    else:
        text += " No recent articles."
    if side["manager_stories"]:
        text += f" Manager talk in {side['manager_stories']} {'story' if side['manager_stories'] == 1 else 'stories'}."
    return text


def verdict(home: dict[str, Any], away: dict[str, Any], names: tuple[str, str]) -> dict[str, Any]:
    """Which side the news favours: fewer important absences (impact) and a better mood."""
    impact_margin, mood_margin = cfg("analysis.news_verdict.impact_margin"), cfg("analysis.news_verdict.mood_margin")
    score, reasons = 0, []
    diff = home["out_impact"] - away["out_impact"]
    if abs(diff) >= impact_margin:
        better = "away" if diff > 0 else "home"
        score += 1 if better == "home" else -1
        worse = names[0] if better == "away" else names[1]
        reasons.append(f"{worse} have more important players reported missing")
    if home["mood"] is not None and away["mood"] is not None and abs(home["mood"] - away["mood"]) >= mood_margin:
        better = "home" if home["mood"] > away["mood"] else "away"
        score += 1 if better == "home" else -1
        reasons.append(f"the news about {names[0] if better == 'home' else names[1]} is more positive")
    favours = "home" if score > 0 else "away" if score < 0 else ("level" if reasons else None)
    if favours == "level":
        reasons.append("the signals point different ways")
    return {"favours": favours, "reasons": reasons}


async def match_news(session, match: Match, players: Any | None) -> dict[str, Any]:
    """The news brief for one match. `players` = the Players page table (current club, impact,
    season minutes), or None while it isn't built yet."""
    now = datetime.now(UTC)
    cutoff = cutoff_for(match.match_date, match.kickoff_at, now)
    start = cutoff - timedelta(days=cfg("analysis.news_days"))
    avail_start = cutoff - timedelta(days=cfg("news.availability.days"))
    sides = {"home": match.home_team_id, "away": match.away_team_id}
    names = dict((await session.execute(select(Team.id, Team.name).where(Team.id.in_(sides.values())))).all())
    sources = {s["name"]: s for s in news_sources()}

    # Articles about either team.
    rows = (await session.execute(
        select(NewsMention.team_id, NewsMention.weight, NewsArticle)
        .join(NewsArticle, NewsArticle.id == NewsMention.article_id)
        .where(NewsMention.team_id.in_(sides.values()), NewsArticle.published_at >= start,
               NewsArticle.published_at < cutoff))).all()
    articles: dict[int, NewsArticle] = {}
    teams_of: dict[int, dict[int, float]] = defaultdict(dict)
    for team_id, weight, article in rows:
        articles[article.id] = article
        teams_of[article.id][int(team_id)] = float(weight)

    # Players named with a status (any article) in the availability window.
    reports = (await session.execute(
        select(NewsMention.player_id, NewsMention.label, NewsMention.status, NewsArticle)
        .join(NewsArticle, NewsArticle.id == NewsMention.article_id)
        .where(NewsMention.player_id.is_not(None), NewsMention.status.is_not(None),
               NewsArticle.published_at >= avail_start, NewsArticle.published_at < cutoff)
        .order_by(NewsArticle.published_at))).all()
    named: dict[int, list[dict[str, str]]] = defaultdict(list)  # article -> players named in it
    for player_id, label, status, article_id in (await session.execute(
            select(NewsMention.player_id, NewsMention.label, NewsMention.status, NewsMention.article_id)
            .where(NewsMention.article_id.in_(list(articles) or [-1]), NewsMention.player_id.is_not(None)))).all():
        named[article_id].append({"id": player_id, "name": label, "status": status})

    def article_view(a: NewsArticle) -> dict[str, Any]:
        source = sources.get(a.provider, {})
        return {"id": a.id, "published_at": a.published_at, "headline": a.headline, "url": a.url,
                "source": a.provider, "source_label": source.get("label", a.provider),
                "kind": source.get("kind", "news"), "language": source.get("language"),
                "sentiment": a.sentiment, "mood": mood_label(a.sentiment), "injury": a.injury,
                "players": named.get(a.id, [])}

    # Current club, impact and this season's minutes per player (Players page table).
    info: dict[int, dict[str, Any]] = {}
    if players is not None and not players.empty:
        current = players[players["current"].fillna(False).astype(bool)
                          & players["current_team_id"].isin(list(sides.values()))]
        latest = current.sort_values("season_start").drop_duplicates("id", keep="last")
        for r in latest.itertuples(index=False):
            info[int(r.id)] = {"team_id": int(r.current_team_id), "impact": float(r.impact), "position": r.position,
                               "minutes": int(r.minutes), "apps": int(r.apps), "season": r.season}
        for team_id in sides.values():  # regulars = the 11 with most minutes this season
            ranked = sorted((p for p in info.values() if p["team_id"] == team_id), key=lambda p: -p["minutes"])
            for p in ranked[:11]:
                p["regular"] = True

    latest_report: dict[int, dict[str, Any]] = {}
    evidence: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for player_id, label, status, article in reports:
        if int(player_id) not in info:
            continue  # not a current player of either team
        latest_report[int(player_id)] = {"name": label, "status": status, "published_at": article.published_at}
        source = sources.get(article.provider, {})
        evidence[int(player_id)].append({"headline": article.headline, "url": article.url, "status": status,
                                         "source_label": source.get("label", article.provider),
                                         "published_at": article.published_at})

    out: dict[str, Any] = {"window": {"from": start, "to": cutoff, "availability_days": cfg("news.availability.days")}}
    shown = cfg("analysis.reported_players")
    for side, team_id in sides.items():
        mine = [a for a in articles.values() if team_id in teams_of[a.id]]
        mood = balanced_mood([(a.provider, teams_of[a.id][team_id], a.sentiment, float(a.injury)) for a in mine])
        kinds: dict[str, int] = defaultdict(int)
        for a in mine:
            kinds[sources.get(a.provider, {}).get("kind", "news")] += 1
        reported = []
        for pid, r in latest_report.items():
            if info[pid]["team_id"] != team_id:
                continue
            reported.append({"id": pid, "name": r["name"], "status": r["status"], "status_label": STATUS_LABEL[r["status"]],
                             "reported_at": r["published_at"], **{k: info[pid].get(k) for k in
                                                                  ("impact", "position", "minutes", "apps", "season")},
                             "regular": bool(info[pid].get("regular")), "evidence": evidence[pid][-3:][::-1]})
        order = {"out": 0, "doubt": 1, "back": 2}
        reported.sort(key=lambda p: (order[p["status"]], -(p["impact"] or 0)))
        n_out, impact_out = absence(reported)
        latest = sorted(mine, key=lambda a: a.published_at, reverse=True)[:cfg("analysis.news_articles")]
        block = {
            "team_id": team_id, "team": names.get(team_id), "articles": len(mine), "sources": mood["sources"],
            "kinds": dict(kinds), "mood": None if mood["sentiment"] is None else round(mood["sentiment"], 3),
            "mood_label": mood_label(mood["sentiment"]), "injury_stories": round(mood["injury"], 2),
            "manager_stories": sum(1 for a in mine if (a.signals or {}).get("manager")),
            "transfer_stories": sum(1 for a in mine if (a.signals or {}).get("transfer")),
            "reported": reported[:shown], "reported_total": len(reported), "out_n": n_out, "out_impact": impact_out,
            "latest": [article_view(a) for a in latest],
        }
        block["summary"] = summary(names.get(team_id, side), block)
        out[side] = block
    shared = sorted((a for a in articles.values() if len(set(teams_of[a.id]) & set(sides.values())) == 2),
                    key=lambda a: a.published_at, reverse=True)
    out["shared"] = [article_view(a) for a in shared[:cfg("analysis.shared_articles")]]
    out["shared_total"] = len(shared)
    out["verdict"] = verdict(out["home"], out["away"], (names.get(sides["home"], "Home"), names.get(sides["away"], "Away")))
    out["players_ready"] = players is not None
    return out
