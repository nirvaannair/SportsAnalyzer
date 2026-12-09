"""Read endpoints for canonical football data, plus the identity review queue."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.orm import aliased

from backend.core.leagues import LEAGUES
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    Competition,
    Match,
    ModelRun,
    OddsQuote,
    Prediction,
    ProviderEntityMapping,
    Season,
    Team,
    TeamMerge,
)
from backend.database.sql import any_of
from backend.identity.mappings import MappingStatus, ResolutionMethod

router = APIRouter(prefix="/api")

PREDICTION_FIELDS = ("p_home", "p_draw", "p_away", "p_over25", "p_btts", "exp_home_goals", "exp_away_goals")


async def _predictions_for(session, match_ids: list[int], model: str) -> dict[int, dict[str, Any]]:
    """Live prediction if there is one, otherwise the backtest prediction."""
    if not match_ids:
        return {}
    rows = (await session.execute(
        select(Prediction, ModelRun.kind)
        .join(ModelRun, ModelRun.id == Prediction.run_id)
        .where(any_of(Prediction.match_id, match_ids), ModelRun.model == model)
    )).all()
    out: dict[int, dict[str, Any]] = {}
    for prediction, kind in sorted(rows, key=lambda r: r[1] == "live"):  # live overwrites backtest
        out[prediction.match_id] = {"source": kind, **{f: getattr(prediction, f) for f in PREDICTION_FIELDS}}
    return out


@router.get("/models")
async def models() -> list[dict[str, Any]]:
    """Latest backtest of each model with its metrics (scored on real results)."""
    async with AsyncSessionFactory() as session:
        runs = (await session.execute(
            select(ModelRun).where(ModelRun.kind == "backtest").order_by(ModelRun.model)
        )).scalars().all()
        live = dict((await session.execute(
            select(ModelRun.model, ModelRun.trained_until).where(ModelRun.kind == "live")
        )).all())
    return [
        {"model": r.model, "created_at": r.created_at, "params": r.params, "metrics": r.metrics,
         "live_trained_until": live.get(r.model), "default": r.model == cfg("strategies.default_model")}
        for r in runs
    ]


@router.get("/models/compare")
async def models_compare() -> dict[str, Any]:
    """Every model against the betting model on the same matches, per market, with intervals (model review ML 9)."""
    from backend.evaluation.comparison import model_comparison

    async with AsyncSessionFactory() as session:
        return await model_comparison(session)


@router.get("/summary")
async def summary() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        teams = (await session.execute(select(func.count()).select_from(Team))).scalar_one()
        matches = (await session.execute(select(func.count()).select_from(Match))).scalar_one()
        odds = (await session.execute(select(func.count()).select_from(OddsQuote))).scalar_one()
        first, last = (await session.execute(select(func.min(Match.match_date), func.max(Match.match_date)))).one()
        review = (await session.execute(
            select(func.count()).select_from(ProviderEntityMapping).where(
                ProviderEntityMapping.entity_type == "team",
                ProviderEntityMapping.status == MappingStatus.UNRESOLVED.value,
            )
        )).scalar_one()
    return {
        "teams": teams, "matches": matches, "odds_quotes": odds,
        "first_match": first, "last_match": last, "identity_review": review,
    }


@router.get("/competitions")
async def competitions() -> list[dict[str, Any]]:
    """Each tracked league with its seasons and match counts."""
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(
            select(Competition.code, Season.start_year, Season.label, func.count(Match.id),
                   func.max(Match.match_date))
            .join(Season, Season.competition_id == Competition.id)
            .join(Match, Match.season_id == Season.id, isouter=True)
            .group_by(Competition.code, Season.start_year, Season.label)
            .order_by(Competition.code, Season.start_year.desc())
        )).all()
    seasons: dict[str, list[dict[str, Any]]] = {}
    for code, start_year, label, n, latest in rows:
        seasons.setdefault(code, []).append(
            {"start_year": start_year, "label": label, "matches": n, "latest": latest}
        )
    return [
        {"code": lg.code, "name": lg.name, "country": lg.country, "tier": lg.tier,
         "seasons": seasons.get(lg.code, [])}
        for lg in LEAGUES
    ]


@router.get("/matches")
async def matches(
    league: str = Query(..., description="league code, e.g. ENG1"),
    season: int = Query(..., description="season start year"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    model: str | None = Query(None, description="model name; default from settings (strategies.default_model)"),
) -> dict[str, Any]:
    """Matches for one league-season, newest first, with closing 1X2 odds and the model's prediction.

    Upcoming matches use the latest live run; finished ones use the walk-forward backtest,
    so every prediction shown is one the model made *before* the match.
    """
    home, away = aliased(Team), aliased(Team)
    async with AsyncSessionFactory() as session:
        base = (
            select(Match.id)
            .join(Competition, Competition.id == Match.competition_id)
            .join(Season, Season.id == Match.season_id)
            .where(Competition.code == league.upper(), Season.start_year == season)
        )
        total = (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
        rows = (await session.execute(
            select(Match, home.name, away.name)
            .join(home, home.id == Match.home_team_id)
            .join(away, away.id == Match.away_team_id)
            .where(Match.id.in_(base))
            .order_by(Match.match_date.desc(), Match.kickoff_at.desc().nulls_last(), Match.id.desc())
            .limit(limit).offset(offset)
        )).all()

        ids = [m.id for m, _, _ in rows]
        odds: dict[int, dict[str, dict[str, float]]] = {}
        if ids:
            quotes = await session.execute(
                select(OddsQuote.match_id, OddsQuote.bookmaker, OddsQuote.market, OddsQuote.selection,
                       OddsQuote.price, OddsQuote.is_closing)
                .where(and_(OddsQuote.match_id.in_(ids), OddsQuote.bookmaker.in_(["pinnacle", "avg"])))
            )
            for match_id, bookmaker, market, selection, price, is_closing in quotes:
                key = f"{bookmaker}:{market}:{'close' if is_closing else 'open'}"
                odds.setdefault(match_id, {}).setdefault(key, {})[selection] = float(price)

        predictions = await _predictions_for(session, ids, model or cfg("strategies.default_model"))

    def best_1x2(match_id: int) -> dict[str, Any] | None:
        book = odds.get(match_id, {})
        for key in ("pinnacle:1x2:close", "avg:1x2:close", "pinnacle:1x2:open", "avg:1x2:open"):
            if len(book.get(key, {})) == 3:
                bookmaker, _, kind = key.split(":")
                return {"bookmaker": bookmaker, "kind": kind, **book[key]}
        return None

    return {
        "total": total,
        "items": [
            {
                "id": m.id, "date": m.match_date, "kickoff_at": m.kickoff_at, "status": m.status,
                "home": home_name, "away": away_name,
                "home_goals": m.home_goals, "away_goals": m.away_goals,
                "ht_home_goals": m.ht_home_goals, "ht_away_goals": m.ht_away_goals,
                "odds_1x2": best_1x2(m.id),
                "prediction": predictions.get(m.id),
            }
            for m, home_name, away_name in rows
        ],
    }


@router.get("/identity/review")
async def identity_review() -> dict[str, Any]:
    """Provider teams the resolver could not match confidently, plus overall mapping counts."""
    async with AsyncSessionFactory() as session:
        pending = (await session.execute(
            select(ProviderEntityMapping).where(
                ProviderEntityMapping.entity_type == "team",
                ProviderEntityMapping.status == MappingStatus.UNRESOLVED.value,
            ).order_by(ProviderEntityMapping.provider_name, ProviderEntityMapping.provider_label)
        )).scalars().all()
        counts = (await session.execute(
            select(ProviderEntityMapping.provider_name, ProviderEntityMapping.status,
                   ProviderEntityMapping.method, func.count())
            .where(ProviderEntityMapping.entity_type == "team")
            .group_by(ProviderEntityMapping.provider_name, ProviderEntityMapping.status,
                      ProviderEntityMapping.method)
        )).all()
        # Automatic decisions that could be wrong, to check and undo (code review D6).
        unsure = (await session.execute(
            select(ProviderEntityMapping, Team.name).join(Team, Team.id == ProviderEntityMapping.canonical_id)
            .where(ProviderEntityMapping.entity_type == "team",
                   ProviderEntityMapping.status == MappingStatus.ACTIVE.value,
                   ProviderEntityMapping.method != ResolutionMethod.MANUAL_OVERRIDE.value,
                   ProviderEntityMapping.confidence < cfg("identity.review_confidence_below"))
            .order_by(ProviderEntityMapping.confidence, ProviderEntityMapping.provider_label))).all()
        merges = (await session.execute(select(TeamMerge).order_by(TeamMerge.merged_at.desc())
                                        .limit(cfg("identity.review_merges_shown")))).scalars().all()
    return {
        "unsure": [
            {"id": m.id, "provider": m.provider_name, "label": m.provider_label, "team_id": m.canonical_id,
             "team": team, "method": m.method, "confidence": m.confidence}
            for m, team in unsure
        ],
        "merges": [
            {"id": g.id, "drop_name": g.drop_name, "keep_name": g.keep_name, "provider": g.provider,
             "votes": g.votes, "merged_at": g.merged_at, "undone_at": g.undone_at,
             "matches": len((g.moved or {}).get("matches.home_team_id", []))
             + len((g.moved or {}).get("matches.away_team_id", []))}
            for g in merges
        ],
        "pending": [
            {
                "id": m.id, "provider": m.provider_name, "provider_id": m.provider_entity_id,
                "label": m.provider_label, "country": m.context.get("country"),
                "fixtures": sum(len(v) for v in m.context.get("fixtures", {}).values()),
                "candidates": m.candidates,
            }
            for m in pending
        ],
        "counts": [
            {"provider": p, "status": s, "method": meth, "count": n} for p, s, meth, n in counts
        ],
    }


class ResolveBody(BaseModel):
    team_id: int


async def _pending_mapping(session, mapping_id: int) -> ProviderEntityMapping:
    mapping = await session.get(ProviderEntityMapping, mapping_id)
    if mapping is None or mapping.entity_type != "team":
        raise HTTPException(404, "Mapping not found")
    return mapping


@router.post("/identity/{mapping_id}/resolve")
async def resolve(mapping_id: int, body: ResolveBody) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        mapping = await _pending_mapping(session, mapping_id)
        if mapping.status != MappingStatus.UNRESOLVED.value:
            # Two answers to the same question (two tabs, a double click): the second one doesn't overwrite the first
            # (code review section 7). Undo a link with "unlink" first.
            raise HTTPException(409, f"'{mapping.provider_label}' was already answered ({mapping.status})")
        team = await session.get(Team, body.team_id)
        if team is None:
            raise HTTPException(404, "Team not found")
        clash = (await session.execute(
            select(ProviderEntityMapping.provider_label).where(
                ProviderEntityMapping.provider_name == mapping.provider_name,
                ProviderEntityMapping.entity_type == "team",
                ProviderEntityMapping.status == MappingStatus.ACTIVE.value,
                ProviderEntityMapping.canonical_id == team.id,
                ProviderEntityMapping.id != mapping.id,
            )
        )).scalar_one_or_none()
        if clash:
            raise HTTPException(409, f"{team.name} is already matched to {mapping.provider_name} team '{clash}'")
        mapping.canonical_id = team.id
        mapping.status = MappingStatus.ACTIVE.value
        mapping.method = ResolutionMethod.MANUAL_OVERRIDE.value
        mapping.confidence = 1.0
        await session.commit()
    return {"ok": True}


@router.post("/identity/{mapping_id}/unmap")
async def unmap(mapping_id: int) -> dict[str, Any]:
    """Undo an automatic team link (code review D6): the provider's team goes back to "needs your answer", is never
    linked to that club automatically again, and the provider's match links to that club's matches are cleared so
    they are linked again."""
    from backend.identity.team_merge import clear_match_mappings

    async with AsyncSessionFactory() as session:
        mapping = await _pending_mapping(session, mapping_id)
        if mapping.status != MappingStatus.ACTIVE.value or mapping.canonical_id is None:
            raise HTTPException(409, "This team isn't linked")
        team_id = mapping.canonical_id
        mapping.context = {**mapping.context, "not": sorted({*mapping.context.get("not", []), team_id})}
        mapping.canonical_id, mapping.status, mapping.method, mapping.confidence = (
            None, MappingStatus.UNRESOLVED.value, None, None)
        matches = (await session.execute(select(Match.id).where(
            (Match.home_team_id == team_id) | (Match.away_team_id == team_id)))).scalars().all()
        cleared = await clear_match_mappings(session, list(matches), provider=mapping.provider_name)
        await session.commit()
    return {"ok": True, "match_links_cleared": cleared}


@router.post("/identity/merges/{merge_id}/undo")
async def undo_team_merge(merge_id: int) -> dict[str, Any]:
    """Split an automatically merged team back into two (code review D6)."""
    from backend.identity.team_merge import undo_merge

    async with AsyncSessionFactory() as session:
        result = await undo_merge(session, merge_id)
        if not result:
            raise HTTPException(404, "Merge not found or already undone")
        await session.commit()
    return {"ok": True, **result}


@router.post("/identity/{mapping_id}/reject")
async def reject(mapping_id: int) -> dict[str, Any]:
    """Mark a provider team as not one of ours (e.g. a cup opponent from another country)."""
    async with AsyncSessionFactory() as session:
        mapping = await _pending_mapping(session, mapping_id)
        mapping.canonical_id = None
        mapping.status = MappingStatus.REJECTED.value
        mapping.method = ResolutionMethod.MANUAL_OVERRIDE.value
        await session.commit()
    return {"ok": True}


@router.get("/results/status")
async def results_status() -> dict:
    """Where recent final scores came from (ESPN / Stake / football-data.co.uk) and what is still waiting."""
    from backend.results import status

    async with AsyncSessionFactory() as session:
        return await status(session)
