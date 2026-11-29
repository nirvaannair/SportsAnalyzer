"""Match analysis window: everything the models know about one match, the two teams side by side.

  * every model's probabilities (1X2, goals, both teams to score, expected goals);
  * prices (Stake when captured, else the market average) and the edge the default model sees;
  * the model inputs for both teams (strength, form, venue form, players, news, schedule, team
    stats), each marked with which side it favours; metrics and labels come from [analysis] settings;
  * recent results, previous meetings, latest news and the most influential current players.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    Competition,
    Match,
    ModelRun,
    NewsArticle,
    NewsMention,
    Prediction,
    Team,
)
from backend.strategies.engine import market_prices, stake_prices

router = APIRouter(prefix="/api/matches")
_features: dict[str, Any] = {"mtime": None, "frame": None}

SELECTIONS = (("1x2", "home", "p_home"), ("1x2", "draw", "p_draw"), ("1x2", "away", "p_away"),
              ("ou25", "over", "p_over25"), ("ou25", "under", None), ("btts", "yes", "p_btts"), ("btts", "no", None))


def _num(value: Any) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) else value


def live_features() -> pd.DataFrame | None:
    """Model inputs saved for upcoming matches at the last prediction refresh (re-read when it changes)."""
    path = PROJECT_ROOT / cfg("analysis.live_features_file")
    if not path.exists():
        return None
    mtime = path.stat().st_mtime
    if _features["mtime"] != mtime:
        _features.update(mtime=mtime, frame=pd.read_pickle(path))
    return _features["frame"]


def favours(home: float | None, away: float | None, better: str) -> str | None:
    """Which side a metric favours: home, away, level (close), or None (not comparable)."""
    if home is None or away is None or better not in ("higher", "lower"):
        return None
    scale = max(abs(home), abs(away))
    if scale == 0 or abs(home - away) <= cfg("analysis.close_margin") * scale:
        return "level"
    home_better = home > away if better == "higher" else home < away
    return "home" if home_better else "away"


def standing(value: float | None, others: pd.Series, better: str) -> float | None:
    """Where a value sits among every team playing soon, 0..1, oriented so that 1 = best
    (for "lower is better" metrics the scale is flipped; for "none" it is the plain percentile)."""
    if value is None or others.empty:
        return None
    share = float(((others < value).sum() + 0.5 * (others == value).sum()) / len(others))
    return round(1 - share if better == "lower" else share, 3)


def compare(row: dict[str, Any] | None, frame: pd.DataFrame | None = None) -> list[dict[str, Any]]:
    """Each [analysis] metric for both teams: values, which side it favours, and each side's standing
    among all teams in `frame` (the saved inputs of every upcoming match)."""
    if row is None:
        return []
    out = []
    for metric in cfg("analysis.metrics"):
        feature, better = metric["feature"], metric["better"]
        home, away = _num(row.get(f"home_{feature}")), _num(row.get(f"away_{feature}"))
        if home is None and away is None:
            continue
        others = pd.Series(dtype=float)
        if frame is not None:
            columns = [c for c in (f"home_{feature}", f"away_{feature}") if c in frame]
            others = pd.concat([frame[c] for c in columns]).dropna() if columns else others
        out.append({**metric, "home": home, "away": away, "favours": favours(home, away, better),
                    "home_standing": standing(home, others, better), "away_standing": standing(away, others, better)})
    return out


def _p(prediction: Prediction, column: str | None, market: str) -> float | None:
    if column:
        return getattr(prediction, column)
    base = prediction.p_over25 if market == "ou25" else prediction.p_btts
    return None if base is None else 1 - base


async def _form(session, team_id: int, before, limit: int) -> list[dict[str, Any]]:
    home, away = aliased(Team), aliased(Team)
    rows = (await session.execute(
        select(Match, home.name, away.name).join(home, home.id == Match.home_team_id)
        .join(away, away.id == Match.away_team_id)
        .where(or_(Match.home_team_id == team_id, Match.away_team_id == team_id), Match.status == "finished",
               Match.home_goals.is_not(None), Match.match_date < before)
        .order_by(Match.match_date.desc()).limit(limit))).all()
    out = []
    for m, h, a in rows:
        is_home = m.home_team_id == team_id
        scored, conceded = (m.home_goals, m.away_goals) if is_home else (m.away_goals, m.home_goals)
        out.append({"date": m.match_date, "opponent": a if is_home else h, "venue": "H" if is_home else "A",
                    "score": f"{m.home_goals}–{m.away_goals}",
                    "result": "W" if scored > conceded else "D" if scored == conceded else "L"})
    return out


async def _news(session, team_id: int, limit: int) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=cfg("analysis.news_days"))
    rows = (await session.execute(
        select(NewsArticle).join(NewsMention, NewsMention.article_id == NewsArticle.id)
        .where(NewsMention.team_id == team_id, NewsArticle.published_at >= since)
        .order_by(NewsArticle.published_at.desc()).limit(limit))).scalars().unique().all()
    positive, negative = cfg("news.mood_positive_above"), cfg("news.mood_negative_below")
    return [{"id": a.id, "published_at": a.published_at, "headline": a.headline, "url": a.url,
             "sentiment": a.sentiment, "injury": a.injury,
             "mood": "good" if a.sentiment > positive else "bad" if a.sentiment < negative else "neutral"}
            for a in rows]


async def _players(team_id: int) -> dict[str, Any] | None:
    from backend.api.routes_players import squad

    try:
        data = await squad(team_id)
    except HTTPException:
        return None
    top = sorted(data["squad"], key=lambda p: p["impact"], reverse=True)[:cfg("analysis.top_players")]
    return {"best_xi_impact": data["best_xi_impact"],
            "top": [{k: p.get(k) for k in ("id", "name", "position", "impact", "minutes", "goals", "assists")}
                    for p in top]}


@router.get("/{match_id}/analysis")
async def analysis(match_id: int) -> dict[str, Any]:
    home_t, away_t = aliased(Team), aliased(Team)
    async with AsyncSessionFactory() as session:
        row = (await session.execute(
            select(Match, home_t, away_t, Competition).join(home_t, home_t.id == Match.home_team_id)
            .join(away_t, away_t.id == Match.away_team_id).join(Competition, Competition.id == Match.competition_id)
            .where(Match.id == match_id))).first()
        if row is None:
            raise HTTPException(404, "Match not found")
        match, home, away, competition = row

        preds = (await session.execute(
            select(ModelRun.model, ModelRun.kind, Prediction).join(Prediction, Prediction.run_id == ModelRun.id)
            .where(Prediction.match_id == match_id))).all()
        by_model: dict[str, Prediction] = {}
        for model, _kind, p in sorted(preds, key=lambda r: r[1] == "live"):  # live overwrites backtest
            by_model[model] = p
        default = cfg("strategies.default_model")
        models = [{"model": name, "default": name == default, "p_home": p.p_home, "p_draw": p.p_draw,
                   "p_away": p.p_away, "p_over25": p.p_over25, "p_btts": p.p_btts,
                   "exp_home_goals": p.exp_home_goals, "exp_away_goals": p.exp_away_goals}
                  for name, p in sorted(by_model.items())]

        stake_px = await stake_prices(session, [match_id])
        market_px = await market_prices(session, [match_id])
        main = by_model.get(default)
        markets = []
        for market, selection, column in SELECTIONS:
            key = (match_id, market, selection)
            price, source = (stake_px[key][0], "stake") if key in stake_px else (market_px.get(key), "market_avg")
            p = _p(main, column, market) if main else None
            markets.append({"market": market, "selection": selection, "p": p, "price": price,
                            "price_source": source if price else None,
                            "fair_price": round(1 / p, 2) if p else None,
                            "edge": round(p * price - 1, 4) if p and price else None})

        form_n, h2h_n = cfg("analysis.form_matches"), cfg("analysis.h2h_matches")
        form = {"home": await _form(session, home.id, match.match_date, form_n),
                "away": await _form(session, away.id, match.match_date, form_n)}
        h2h_rows = (await session.execute(
            select(Match).where(or_(and_(Match.home_team_id == home.id, Match.away_team_id == away.id),
                                    and_(Match.home_team_id == away.id, Match.away_team_id == home.id)),
                                Match.status == "finished", Match.home_goals.is_not(None),
                                Match.match_date < match.match_date)
            .order_by(Match.match_date.desc()).limit(h2h_n))).scalars().all()
        h2h = [{"date": m.match_date, "home": home.name if m.home_team_id == home.id else away.name,
                "away": away.name if m.home_team_id == home.id else home.name,
                "score": f"{m.home_goals}–{m.away_goals}",
                "winner": None if m.home_goals == m.away_goals else
                ("home" if (m.home_goals > m.away_goals) == (m.home_team_id == home.id) else "away")}
               for m in h2h_rows]
        n_news = cfg("analysis.news_articles")
        news = {"home": await _news(session, home.id, n_news), "away": await _news(session, away.id, n_news)}

    frame = live_features()
    feature_row = None
    if frame is not None:
        hit = frame[frame["match_id"] == match_id]
        if not hit.empty:
            feature_row = hit.iloc[0].to_dict()
    metrics = compare(feature_row, frame)
    tally = {side: sum(1 for m in metrics if m["favours"] == side) for side in ("home", "away", "level")}

    return {
        "match": {"id": match.id, "date": match.match_date, "kickoff_at": match.kickoff_at, "status": match.status,
                  "home_goals": match.home_goals, "away_goals": match.away_goals,
                  "league": competition.code, "league_name": competition.name},
        "home": {"id": home.id, "name": home.name}, "away": {"id": away.id, "name": away.name},
        "models": models, "default_model": default, "markets": markets,
        "metrics": metrics, "tally": tally,
        "metrics_note": None if feature_row is not None else
        "Side-by-side model inputs are kept for upcoming matches only (saved at each prediction refresh).",
        "form": form, "h2h": h2h, "news": news,
    }


@router.get("/{match_id}/players")
async def players(match_id: int) -> dict[str, Any]:
    """Most influential current players of both teams (loaded after the rest of the window)."""
    async with AsyncSessionFactory() as session:
        match = await session.get(Match, match_id)
    if match is None:
        raise HTTPException(404, "Match not found")
    return {"home": await _players(match.home_team_id), "away": await _players(match.away_team_id)}
