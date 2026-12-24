"""Live analysis page: what the ML system is predicting right now for the matches the Stake helper sees,
and how it gets there.

  * GET /api/live: the data feeding the models (per source), the models and how they score, and every
    upcoming match the helper has linked to Stake with each model's chances, the selected-pick
    correction, Stake's price, the value and what the strategies decided;
  * GET /api/live/{match_id}/explain: why the XGBoost model says what it says for one match: each input's
    push towards home / draw / away, over 2.5 goals and both teams scoring (XGBoost's own SHAP
    contributions, `pred_contribs`), grouped by kind of data.

Read-only. Prices only enter after the models have spoken (value = chance x price - 1); nothing here
feeds odds to a model.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from backend.api.routes_analysis import SELECTIONS, _p, live_features
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    AfPlayerMatch,
    AfPlayerSeason,
    AppSetting,
    Competition,
    Match,
    ModelRun,
    NewsArticle,
    OddsQuote,
    Prediction,
    RawProviderObservation,
    StakeFixture,
    Team,
    TeamMatchStats,
    TrainingRun,
)
from backend.strategies.engine import market_prices, stake_prices, sure_rule

router = APIRouter(prefix="/api/live")

# --------------------------------------------------------------------------- feature names in plain words

_STAT_WORDS = {"gf": "goals scored", "ga": "goals conceded", "sf": "shots", "sa": "shots faced",
               "stf": "shots on target", "sta": "shots on target faced", "cf": "corners", "ca": "corners faced",
               "pts": "points"}
_WORDS = {
    "elo": "Elo rating", "att": "attack rating (goals)", "def": "defence rating (goals)",
    "sot_att": "attack rating (shots on target)", "sot_def": "defence rating (shots on target)",
    "finishing_l10": "finishing (goals per shot on target)", "rest_days": "days of rest",
    "played_season": "matches played this season", "played_total": "matches in our history",
    "xi_impact": "expected XI strength", "xi_minutes": "starters' recent minutes",
    "regulars_out": "regulars not starting", "regulars_out_impact": "impact of missing regulars",
    "lu_xi_impact": "announced XI strength", "lu_xi_minutes": "announced starters' recent minutes",
    "lu_regulars_out": "regulars not in the announced XI", "lu_regulars_out_impact": "impact of regulars left out",
    "news_n7": "news stories (7 days)", "news_sentiment7": "news mood (7 days)",
    "news_injury7": "injury stories (7 days)", "news_out_n": "players reported out",
    "news_out_impact": "impact of players reported out",
    "eu_days_since": "days since last European game", "eu_days_until": "days until next European game",
    "eu_n_recent": "European games in the last weeks", "eu_pts_recent": "European points per game",
    "eu_gd_recent": "European goal difference per game",
    "afp_rating_l5": "player ratings, last 5 games", "afp_squad_rating": "regulars' rating",
    "afp_avail_rating": "rating of the regulars available", "afp_missing_share": "share of regulars' minutes missing",
    "coach_days": "days the coach has been in charge", "coach_changes_year": "coaches in the past year",
    "ce_elo": "ClubElo rating", "ce_elo_diff": "ClubElo difference (home - away)",
    "elo_diff": "Elo difference (home - away)", "tier": "division", "season_progress": "point of the season",
    "month": "month", "league_code": "league", "rating_xg_home": "expected home goals (ratings)",
    "rating_xg_away": "expected away goals (ratings)", "rating_sot_home": "expected home shots on target",
    "rating_sot_away": "expected away shots on target", "h2h_n": "previous meetings",
    "h2h_gd": "goal difference in previous meetings", "h2h_goals": "goals per previous meeting",
    "promoted": "promoted last season", "relegated": "relegated last season",
    "league_goals_season": "league goals per game this season",
    "sq_rating": "squad rating (last season's stats)", "sq_ga90": "squad goals + assists per 90 (last season)",
    "sq_games": "squad games played last season", "sq_top_tier": "squad's share of top-division minutes",
    "sqc_in_n": "players signed since last season", "sqc_out_n": "players gone since last season",
    "sqc_net_games": "games gained in transfers (signed - gone)",
    "sqc_net_quality": "quality gained in transfers (signed - gone)",
    "sqc_kept_share": "share of last season's minutes still at the club",
    "tq_ppg": "points per game last season", "tq_gd_pg": "goal difference per game last season",
    "tq_rank_share": "league place last season (0 = top)", "tq_venue_ppg": "home/away points per game last season",
    "tq_xg_pg": "xG per game last season", "tq_xga_pg": "xG conceded per game last season",
    "tq_ppg_prev2": "points per game two seasons ago", "tq_division_change": "promoted (+1) / relegated (-1)",
    "stk_left": "share of league games still to play", "stk_up": "points needed for the next place that matters",
    "stk_down": "cushion over the place below that matters", "stk_open": "still plays for something (1) or not (0)",
    "stk_motivation": "only home (+1) / only away (-1) still plays for something",
    "stk_both_dead": "neither side has anything left to play for",
}
# Kind of data each input comes from (first match wins), for the "what it is based on" view.
_KINDS: tuple[tuple[str, str], ...] = (
    (r"^eu_", "European games"), (r"^afp_", "Player ratings"), (r"^coach_", "Coach"), (r"^ce_", "ClubElo"), (r"^news_", "News"), (r"^injured_", "Injuries"), (r"^ts_", "Team match stats"),
    (r"^(xi_|regulars_)", "Players & lineups"), (r"^venue_", "Home / away form"),
    (r"^(elo|att|def|sot_att|sot_def|rating_|cre_)", "Team strength"), (r"^h2h_", "Head to head"),
    (r"^(rest_days|played_|season_progress|month)", "Schedule"), (r"^(tier|league_code)", "League"),
    (r"^(promoted|relegated|league_goals_season)", "Season context"),
    (r"^stk_", "What's at stake"), (r"^sq_", "Squad strength"), (r"^sqc_", "Squad changes"), (r"^tq_", "Last season's quality"),
    (r"^bzs_", "Match stats (Bzzoiro)"), (r"^bzx_", "xG (Bzzoiro)"),
    (r".", "Recent form"),
)


def _base(feature: str) -> tuple[str | None, str]:
    for side in ("home", "away"):
        if feature.startswith(f"{side}_"):
            return side, feature[len(side) + 1:]
    return None, feature


def _created_label(base: str) -> str | None:
    """The ratings on chances created (features.created_ratings), each with its own words from the settings."""
    for name, rating in cfg("features.created_ratings").items():
        label = {f"{name}_att": "attack rating", f"{name}_def": "defence rating",
                 f"rating_{name}_home": "expected home goals", f"rating_{name}_away": "expected away goals",
                 f"rating_{name}_gap": "expected goal gap (home - away)"}.get(base)
        if label:
            return f"{label}, {rating['about']}"
    return None


def describe(feature: str) -> dict[str, Any]:
    """{side, base, label, kind} for a model input name."""
    side, base = _base(feature)
    label = _WORDS.get(base) or _created_label(base)
    if label is None:
        if m := re.fullmatch(r"(\w+?)_l(\d+)", base):
            stat, n = m.groups()
            venue = stat.startswith("venue_")
            word = _STAT_WORDS.get(stat.removeprefix("venue_"), stat)
            label = f"{'home/away ' if venue else ''}{word} per game, last {n}"
        elif m := re.fullmatch(r"(\w+?)_ewm", base):
            label = f"{_STAT_WORDS.get(m.group(1), m.group(1))}, weighted recent form"
        elif m := re.fullmatch(r"ts_(\w+)_(for|against)", base):
            name = m.group(1).replace("af_expected_goals", "xG")
            label = f"{name} ({'own' if m.group(2) == 'for' else 'allowed'}, recent)"
        elif m := re.fullmatch(r"(?:afs|bzs)_(\w+)_(for|against)", base):
            label = f"{m.group(1).replace('_', ' ')} ({'own' if m.group(2) == 'for' else 'allowed'}, recent)"
        elif m := re.fullmatch(r"(?:afx|bzx)_(\w+)", base):
            label = {"xg_for": "xG, recent", "xg_against": "xG allowed, recent", "finish": "goals minus xG, recent",
                     "keep": "goals allowed minus xG allowed, recent"}.get(m.group(1), m.group(1))
        elif m := re.fullmatch(r"injured_(\w+)", base):
            label = f"players {m.group(1)} (injury list)"
        else:
            label = base.replace("_", " ")
    kind = next(k for pattern, k in _KINDS if re.match(pattern, base))
    return {"side": side, "base": base, "label": label, "kind": kind}


def _num(value: Any) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) or math.isinf(value) else value


# --------------------------------------------------------------------------- the data feeding the models

_SOURCES_CACHE: dict[str, Any] = {"at": None, "data": None}


async def _sources(session) -> list[dict[str, Any]]:
    """The source counts, kept for live.sources_cache_seconds (code review P2): about ten count(*) queries, one over
    1.4M player rows, ran on every 60-second poll of this page and took 1.6-2.6 s."""
    now = time.monotonic()
    if _SOURCES_CACHE["data"] is not None and now - _SOURCES_CACHE["at"] < cfg("live.sources_cache_seconds"):
        return _SOURCES_CACHE["data"]
    data = await _count_sources(session)
    _SOURCES_CACHE.update(at=now, data=data)
    return data


async def _count_sources(session) -> list[dict[str, Any]]:
    """Each kind of data and how much of it the models can draw on today."""
    from backend.database.models import MatchPlayer

    raw = dict((await session.execute(select(RawProviderObservation.provider_name, func.count())
                                      .group_by(RawProviderObservation.provider_name))).all())
    finished = (await session.execute(select(func.count()).select_from(Match).where(Match.status == "finished"))).scalar_one()
    lineups = (await session.execute(select(func.count(func.distinct(MatchPlayer.match_id))))).scalar_one()
    week = datetime.now(UTC) - timedelta(days=cfg("live.news_days"))
    news = (await session.execute(select(func.count()).select_from(NewsArticle))).scalar_one()
    news_week = (await session.execute(select(func.count()).select_from(NewsArticle)
                                       .where(NewsArticle.published_at >= week))).scalar_one()
    stats = (await session.execute(select(func.count()).select_from(TeamMatchStats))).scalar_one()
    xg = (await session.execute(select(func.count()).select_from(TeamMatchStats).where(
        TeamMatchStats.stats.has_key("af_expected_goals")))).scalar_one()
    af_players = (await session.execute(select(func.count()).select_from(AfPlayerMatch))).scalar_one()
    coaches = (await session.execute(select(func.count()).select_from(RawProviderObservation).where(
        RawProviderObservation.provider_name == "api_football", RawProviderObservation.endpoint == "coachs"))).scalar_one()
    transfer_lists = (await session.execute(select(func.count()).select_from(RawProviderObservation).where(
        RawProviderObservation.provider_name == "api_football",
        RawProviderObservation.endpoint == "transfers"))).scalar_one()
    player_seasons = (await session.execute(select(func.count()).select_from(AfPlayerSeason))).scalar_one()
    stake_linked = (await session.execute(select(func.count()).select_from(StakeFixture)
                                          .where(StakeFixture.match_id.is_not(None)))).scalar_one()
    priced = (await session.execute(select(func.count(func.distinct(OddsQuote.match_id))).where(
        OddsQuote.source == "odds_api"))).scalar_one()
    return [
        {"key": "results", "label": "Results & match stats", "source": "football-data.co.uk, ESPN, football-data.org",
         "count": finished, "unit": "finished matches", "feeds": "Elo, attack/defence ratings, form, head to head"},
        {"key": "lineups", "label": "Lineups", "source": "ESPN (Scrapy)", "count": lineups, "unit": "matches",
         "feeds": "player impact, expected XI strength"},
        {"key": "news", "label": "News", "source": "ESPN + RSS feeds (Scrapy)", "count": news,
         "unit": f"articles ({news_week} in {cfg('live.news_days')} days)", "feeds": "news mood, players reported out"},
        {"key": "team_stats", "label": "Team stats & xG", "source": "ESPN, API-Football", "count": stats,
         "unit": f"team-matches ({xg} with xG)", "feeds": "possession, passing, xG for and against"},
        {"key": "injuries", "label": "Injury lists", "source": "API-Football", "count": raw.get("api_football", 0),
         "unit": "API responses", "feeds": "players ruled out / doubtful"},
        {"key": "af_players", "label": "Player ratings", "source": "API-Football (Pro)", "count": af_players,
         "unit": "player-matches", "feeds": "team rating, regulars' strength, missing regulars"},
        {"key": "coaches", "label": "Coach histories", "source": "API-Football (Pro)", "count": coaches,
         "unit": "clubs", "feeds": "days the coach has been in charge, recent coach changes"},
        {"key": "squads", "label": "Squads, transfers & last season", "source": "API-Football (Pro)",
         "count": player_seasons, "unit": f"player-seasons ({transfer_lists} club transfer lists)",
         "feeds": "squad strength on the match day, squad changes, last season's table and xG"},
        {"key": "bzzoiro", "label": "Match stats (free)", "source": "Bzzoiro Sports Data", "count": raw.get("bzzoiro", 0),
         "unit": "API responses", "feeds": "shots, big chances, possession and measured xG as recent form (after API-Football Pro ends too)"},
        {"key": "clubelo", "label": "ClubElo ratings", "source": "ClubElo", "count": raw.get("clubelo", 0),
         "unit": "API responses", "feeds": "cross-league club strength (off until its method is checked)"},
        {"key": "europe", "label": "Champions League & squads", "source": "football-data.org",
         "count": raw.get("football_data_org", 0), "unit": "API responses",
         "feeds": "European fixture congestion and form, current squads, fast final scores"},
        {"key": "stake", "label": "Stake prices", "source": "Stake helper (your tab)", "count": stake_linked,
         "unit": "fixtures linked", "feeds": "price only (never a model input): value = chance x price - 1"},
        {"key": "odds_api", "label": "Market prices", "source": "The Odds API", "count": priced,
         "unit": "matches priced", "feeds": "price only (never a model input): sharp price, O/U and BTTS prices, closing line"},
    ]


async def _models(session) -> dict[str, Any]:
    runs = (await session.execute(select(ModelRun).where(ModelRun.kind == "backtest"))).scalars().all()
    scores = {r.model: _num(((r.metrics or {}).get("1x2") or {}).get("logloss")) for r in runs}
    market = next((_num((r.metrics or {}).get("market_reference_1x2", {}).get("logloss"))
                   for r in runs if (r.metrics or {}).get("market_reference_1x2")), None)
    run = (await session.execute(select(TrainingRun).where(TrainingRun.status == "finished")
                                 .order_by(TrainingRun.id.desc()).limit(1))).scalar_one_or_none()
    groups = dict((run.args or {}).get("feature_groups") or {}) if run else {}
    labels = {name: g["label"] for name, g in cfg("training.feature_groups").items()}
    return {
        "default": cfg("strategies.default_model"),
        "scores": [{"model": m, "logloss": s} for m, s in sorted(scores.items(), key=lambda kv: kv[1] or math.inf)
                   if s is not None],
        "market_logloss": market,
        "training_run": None if run is None else {"id": run.id, "finished_at": run.finished_at,
                                                  "data": (run.results or {}).get("data")},
        "groups": [{"name": n, "label": labels.get(n, n), "on": bool(groups.get(n))} for n in labels],
    }


# --------------------------------------------------------------------------- matches

async def _latest_live(session, match_ids: list[int]) -> dict[int, dict[str, Prediction]]:
    rows = (await session.execute(
        select(ModelRun.model, ModelRun.id, Prediction).join(Prediction, Prediction.run_id == ModelRun.id)
        .where(ModelRun.kind == "live", Prediction.match_id.in_(match_ids)))).all()
    out: dict[int, dict[str, tuple[int, Prediction]]] = {}
    for model, run_id, p in rows:
        current = out.setdefault(p.match_id, {}).get(model)
        if current is None or run_id > current[0]:
            out[p.match_id][model] = (run_id, p)
    return {m: {model: p for model, (_rid, p) in by.items()} for m, by in out.items()}


async def _decisions(session) -> dict[int, list[dict[str, Any]]]:
    """What the latest strategy cycle decided per match (Autopilot log)."""
    from backend.autopilot import LOG_KEY

    row = await session.get(AppSetting, LOG_KEY)
    log = list(row.value) if row and isinstance(row.value, list) else []
    out: dict[int, list[dict[str, Any]]] = {}
    if not log:
        return out
    for strategy in log[0].get("strategies") or []:
        for decision in strategy.get("decisions") or []:
            for leg in decision.get("legs") or [decision]:
                match_id = leg.get("match_id")
                if match_id is not None:
                    out.setdefault(int(match_id), []).append({"strategy": strategy.get("name"),
                                                              "mode": strategy.get("mode"),
                                                              "market": leg.get("market"),
                                                              "selection": leg.get("selection")})
    return out


@router.get("")
async def overview() -> dict[str, Any]:
    from backend.evaluation.picks import corrector, load_state

    now = datetime.now(UTC)
    home_t, away_t = aliased(Team), aliased(Team)
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(
            select(Match, home_t.name, away_t.name, Competition.code, Competition.name, StakeFixture)
            .join(StakeFixture, StakeFixture.match_id == Match.id)
            .join(home_t, home_t.id == Match.home_team_id).join(away_t, away_t.id == Match.away_team_id)
            .join(Competition, Competition.id == Match.competition_id)
            .where(Match.status == "scheduled", Match.match_date >= date.today(),
                   Match.match_date <= date.today() + timedelta(days=cfg("live.lookahead_days")))
            .order_by(Match.kickoff_at.nulls_last(), Match.match_date))).all()
        seen: set[int] = set()
        fixtures = []
        for match, home, away, league, league_name, fixture in rows:
            kickoff = match.kickoff_at or fixture.start_time
            if match.id in seen or (kickoff and kickoff < now):
                continue
            seen.add(match.id)
            fixtures.append((match, home, away, league, league_name, fixture, kickoff))
        fixtures = fixtures[: cfg("live.max_matches")]
        ids = [f[0].id for f in fixtures]
        preds = await _latest_live(session, ids)
        from backend.forward import untemper_1x2, untemper_goals

        run_params = dict((await session.execute(
            select(ModelRun.model, ModelRun.params).where(ModelRun.kind == "live"))).all())
        prices = await stake_prices(session, ids)
        from backend.evaluation.reference_prices import reference

        refs = await reference(session, ids)  # The Odds API: sharp / average / best price (price only)
        paper_px = await market_prices(session, ids)  # what paper bets are paid at when Stake has no price
        fix = await corrector(session)
        picks_state = await load_state(session)
        from backend.evaluation import edge_reality

        reality = await edge_reality.load(session)
        sure = await sure_rule(session)
        decisions = await _decisions(session)
        sources = await _sources(session)
        models = await _models(session)
        from backend.patterns import live_record

        pattern_live = await live_record(session)

    default = cfg("strategies.default_model")
    value_edge = cfg("forward.value_min_edge")
    matches = []
    for match, home, away, league, league_name, fixture, kickoff in fixtures:
        by_model = preds.get(match.id, {})
        main = by_model.get(default)
        # The pick correction works on the model's chance before the forward-test temperature (code review L9).
        params = run_params.get(default)
        untempered = {**dict(zip(("p_home", "p_draw", "p_away"), untemper_1x2(
            main.p_home, main.p_draw, main.p_away, (params or {}).get("temperature")), strict=True)),
            **untemper_goals(main, params)} if main else {}
        selections = []
        for market, selection, column in SELECTIONS:
            p_raw = _p(main, column, market) if main else None
            if column:
                p_fit = untempered.get(column)
            else:  # under / no: the other side of the goal market's own chance
                base = untempered.get("p_over25" if market == "ou25" else "p_btts")
                p_fit = None if base is None else 1 - base
            p = fix(default, market, league, float(p_raw), p_fit, selection) if p_raw is not None else None
            key = (match.id, market, selection)
            price = prices.get(key, (None, None))[0]
            price_source = "stake" if price else None
            if not price and paper_px.get(key):
                price, price_source = paper_px[key], "market_avg"
            ref = refs.get(key) or {}
            edge = p * price - 1 if p is not None and price else None
            very_sure = bool(sure and p is not None and edge is not None
                             and p >= sure["min_chance"] and edge >= sure["min_edge"])
            # What bets with the model's own edge at this level did in the backtest (closing prices).
            raw_edge = p_raw * price - 1 if p_raw is not None and price else None
            selections.append({
                "market": market, "selection": selection, "p_raw": p_raw, "p": p, "price": price,
                "price_source": price_source, "sharp": ref.get("sharp"), "fair": ref.get("fair"),
                "market_avg": ref.get("avg"), "best": ref.get("max"), "ref_at": ref.get("at"),
                "implied": 1 / price if price else None, "edge": edge,
                "verdict": None if edge is None else ("value" if edge >= value_edge else "no value"),
                "very_sure": very_sure, "raw_edge": raw_edge,
                "history": edge_reality.lookup(reality, market, raw_edge),
            })
        priced = [s for s in selections if s["edge"] is not None]
        best = max(priced, key=lambda s: s["edge"]) if priced else None
        matches.append({
            "id": match.id, "kickoff": kickoff, "league": league, "league_name": league_name,
            "home": home, "away": away, "stake_name": fixture.name,
            "models": [{"model": name, "default": name == default, "p_home": p.p_home, "p_draw": p.p_draw,
                        "p_away": p.p_away, "p_over25": p.p_over25, "p_btts": p.p_btts,
                        "exp_home_goals": p.exp_home_goals, "exp_away_goals": p.exp_away_goals}
                       for name, p in sorted(by_model.items())],
            "selections": selections, "best": best, "decisions": decisions.get(match.id, []),
            "patterns": _match_patterns(pattern_live, match.id, default),
        })
    return {
        "at": now, "default_model": default, "value_edge": value_edge,
        "correction": {"active": bool(picks_state.get("active")) and bool(cfg("picks.apply_to_strategies")),
                       "picks": picks_state.get("n_unique", 0), "pooled": picks_state.get("pooled")},
        "sure_mode": sure, "sources": sources, "models": models, "matches": matches,
        "edge_reality": {"model": reality.get("model"), "bands": reality.get("bands") or [],
                         "n_matches": reality.get("n_matches", 0), "computed_at": reality.get("computed_at"),
                         "any_profitable": edge_reality.any_profitable(reality)} if reality else None,
        "patterns": {"run_id": pattern_live.get("run_id"), "adopted": pattern_live.get("adopted", []),
                     "at": pattern_live.get("at"), "model": pattern_live.get("model")},
    }


def _match_patterns(record: dict[str, Any], match_id: int, model: str) -> dict[str, Any] | None:
    """What the pattern corrector did (or would do, where not adopted) to this match's chances."""
    entry = (record.get("matches") or {}).get(str(match_id))
    if not entry or record.get("model") != model:
        return None
    return {"raw": entry["raw"], "corrected": entry["corrected"], "adopted": record.get("adopted", []),
            "items": sorted(entry.get("patterns", []), key=lambda p: -abs(p.get("effect", 0)))}


# --------------------------------------------------------------------------- why: each input's push

_explainer_cache: dict[str, Any] = {"key": None}


def _explainer() -> dict[str, Any] | None:
    """The trained model whose reasons are shown: of the models the strategies bet with, the first that can tell how
    much every input counts. When none of them can (the neural net), the first saved one that can. None = nothing
    trained yet."""
    from backend.models.ml import (
        ML_MODELS,
        MODEL_CLASSES,
        load_ensemble,
        load_feature_groups,
        load_league_choice,
    )
    from backend.training import MODEL_DIR

    betting = load_ensemble(MODEL_DIR) or []
    able = [f for f in ML_MODELS if hasattr(MODEL_CLASSES[f], "contributions") and (MODEL_DIR / f / "meta.json").exists()]
    if not able:
        return None
    family = min(able, key=lambda f: f not in betting)
    folder = MODEL_DIR / family
    key = (family, (folder / "meta.json").stat().st_mtime)
    if _explainer_cache["key"] != key:
        _explainer_cache.update(key=key, family=family, model=MODEL_CLASSES[family].load(folder),
                                groups=load_feature_groups(folder), choice=load_league_choice(folder))
    return _explainer_cache


def explain_row(row: pd.DataFrame) -> dict[str, Any]:
    """What every input did to this match's prediction, in log odds against an average match."""
    from backend.models.features import apply_feature_groups

    cache = _explainer()
    if cache is None:
        raise HTTPException(409, "No trained model yet (train one on the Training page).")
    if any(feature not in row.columns for feature in cache["model"].features):
        raise HTTPException(409, "The saved inputs of the upcoming matches are older than the trained model. "
                                 "The next prediction refresh renews them.")
    rows = apply_feature_groups(row, cache["groups"])  # exactly what the live model saw
    variant, features, contrib = cache["model"].contributions(rows, cache["choice"])
    out = []
    one = rows.iloc[0]
    for i, feature in enumerate(features):
        home, draw, away = contrib["1x2"][:, i] if contrib["1x2"].ndim == 2 else np.zeros(3)
        entry = {"feature": feature, **describe(feature), "value": _num(one.get(feature)),
                 "home": float(home), "draw": float(draw), "away": float(away),
                 "over25": float(contrib["over25"][i]), "btts": float(contrib["btts"][i])}
        entry["weight"] = abs(entry["home"] - entry["away"]) + abs(entry["draw"]) + abs(entry["over25"]) + abs(entry["btts"])
        out.append(entry)
    blanked = [g for g, on in cache["groups"].items() if not on]
    return {"model": cache["family"], "variant": variant, "inputs": out, "groups_off": blanked,
            "bias": {"home": float(contrib["1x2"][0, -1]) if contrib["1x2"].ndim == 2 else None,
                     "over25": float(contrib["over25"][-1]), "btts": float(contrib["btts"][-1])}}


@router.get("/{match_id}/explain")
async def explain(match_id: int) -> dict[str, Any]:
    frame = live_features()
    if frame is None:
        raise HTTPException(409, "No saved model inputs yet (they are saved at each prediction refresh).")
    hit = frame[frame["match_id"] == match_id]
    if hit.empty:
        raise HTTPException(404, "This match has no saved model inputs (not in the last prediction refresh).")
    result = await asyncio.to_thread(explain_row, hit.reset_index(drop=True))
    inputs = result["inputs"]
    top_n = cfg("live.top_inputs")
    kinds: dict[str, dict[str, float]] = {}
    for e in inputs:
        k = kinds.setdefault(e["kind"], {"home_away": 0.0, "draw": 0.0, "goals": 0.0, "btts": 0.0, "weight": 0.0})
        k["home_away"] += e["home"] - e["away"]
        k["draw"] += e["draw"]
        k["goals"] += e["over25"]
        k["btts"] += e["btts"]
        k["weight"] += e["weight"]
    total = sum(k["weight"] for k in kinds.values()) or 1.0
    used = [e for e in inputs if e["value"] is not None]

    def top(key) -> list[dict[str, Any]]:
        ranked = sorted(inputs, key=key, reverse=True)[:top_n]
        return [{k: e[k] for k in ("feature", "label", "side", "kind", "value", "home", "draw", "away",
                                    "over25", "btts")} for e in ranked]

    return {
        "match_id": match_id, "model": result["model"], "variant": result["variant"], "groups_off": result["groups_off"],
        "inputs_total": len(inputs), "inputs_known": len(used), "bias": result["bias"],
        "kinds": sorted(({"kind": k, "share": v["weight"] / total, **v} for k, v in kinds.items()),
                        key=lambda r: -r["share"]),
        "top_1x2": top(lambda e: abs(e["home"] - e["away"]) + abs(e["draw"])),
        "top_goals": top(lambda e: abs(e["over25"])),
        "top_btts": top(lambda e: abs(e["btts"])),
    }
