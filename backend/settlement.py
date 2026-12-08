"""What a match's result means for bets, mock bets and legs: void matches, corrected scores, duplicate rows.

* **Void matches** (code review L3). The sources send cancelled, abandoned and awarded matches (API-Football
  CANC/ABD/AWD/WO, football-data.org CANCELLED/AWARDED, ESPN's own words; `results.void_statuses`): such a match
  becomes `void` and every pick on it is void, as Stake does. A postponed match (`results.postponed_statuses`) stays
  scheduled, because it may be moved to a new date; if it hasn't been played `results.postponed_void_hours` after
  its kick-off it is void. A match with no result at all `results.no_result_void_hours` after kick-off is void for
  paper slips, mock bets and legs (real slips wait for Stake, which decides what it pays). In a multi a void leg
  counts at price 1.0; a slip whose every leg is void returns its stake.
* **Score corrections** (code review L8). football-data.co.uk is the reference source and may correct a score a
  faster source set. The change is recorded (app setting `score_changes`, and the log) and everything decided on
  the old score is decided again: paper slips, leg results, the forward test's scores and mock bets (and with them
  the temperature fit and the pick correction, which are refitted from those).
* **Duplicate rows** (code review L7). When a match moves to a date where a row for the same teams already exists,
  the two rows are merged instead of one being moved onto the other (which broke `uq_matches_teams_date` and
  stopped every result source behind it).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import Index, UniqueConstraint, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.matchtime import kickoff_time
from backend.core.settings import cfg
from backend.database.models import AppSetting, Base, BetLeg, ForwardPrediction, Match, StrategyBet

log = logging.getLogger("sportsanalyzer.results")
VOID = "void"  # Match.status of a cancelled, abandoned or awarded match (a name, like "finished")
SCORE_CHANGES_KEY = "score_changes"


# ----------------------------------------------------------------------------- void matches

def source_state(source: str, status: str | None) -> str | None:
    """'void' / 'postponed' for a source's status word, else None."""
    if not status:
        return None
    word = str(status).strip().lower()
    if word in {w.lower() for w in (cfg("results.void_statuses").get(source) or [])}:
        return "void"
    if word in {w.lower() for w in (cfg("results.postponed_statuses").get(source) or [])}:
        return "postponed"
    return None


async def apply_status(session: AsyncSession, match_id: int, source: str, status: str | None,
                       now: datetime | None = None) -> str:
    """Record a source's void or postponed status on a match that has no final score. -> void | postponed |
    finished | skipped."""
    state = source_state(source, status)
    match = await session.get(Match, match_id)
    if state is None or match is None:
        return "skipped"
    if match.status == "finished":
        return "finished"  # a score wins over a later status word (e.g. a replay that was played)
    now = now or datetime.now(UTC)
    if state == "void":
        if match.status != VOID:
            log.info("match %s is void (%s says %s)", match_id, source, status,
                     extra={"context": {"match_id": match_id, "source": source, "status": status}})
        match.status = VOID
    match.stats = {**(match.stats or {}), state: {"source": source, "status": status, "at": now.isoformat()}}
    return state


def void_reason(match: Match, code: str | None, now: datetime | None = None, *, real: bool = False) -> str | None:
    """Why picks on this match are void now, or None (it has a score, or may still be played).

    real=True (a slip placed on Stake): only a void status counts; how long a result takes doesn't, because Stake
    decides what it pays."""
    if match.status == "finished" and match.home_goals is not None and match.away_goals is not None:
        return None
    if match.status == VOID:
        info = (match.stats or {}).get("void") or {}
        return f"{info.get('source', 'a source')} says {info.get('status', 'void')}"
    if real:
        return None
    now = now or datetime.now(UTC)
    started = kickoff_time(match.kickoff_at, match.match_date, code)
    postponed = (match.stats or {}).get("postponed")
    hours = cfg("results.postponed_void_hours") if postponed else cfg("results.no_result_void_hours")
    if now - started >= timedelta(hours=hours):
        return (f"postponed ({postponed.get('source')}) and not played within {hours} h" if postponed
                else f"no result {hours} h after kick-off")
    return None


def leg_result(market: str, selection: str, match: Match | None, code: str | None, now: datetime | None = None,
               *, real: bool = False) -> str | None:
    """won / lost / void for one pick, or None while undecided."""
    from backend.strategies.core import won

    if match is None:
        return None
    if match.status == "finished" and match.home_goals is not None and match.away_goals is not None:
        return "won" if won(market, selection, match.home_goals, match.away_goals) else "lost"
    return "void" if void_reason(match, code, now, real=real) else None


def multi_settlement(results: list[str | None], prices: list[float | None]) -> tuple[str, float] | None:
    """(status, price) of a multi from its legs' results, as Stake settles it: lost as soon as one leg lost; a void
    leg counts at price 1.0; won once every other leg won; void when every leg is void. None while undecided."""
    if any(r == "lost" for r in results):
        return "lost", 0.0
    if any(r is None for r in results):
        return None
    price = 1.0
    for result, leg_price in zip(results, prices, strict=True):
        if result == "won":
            price *= float(leg_price or 1.0)
    if all(r == "void" for r in results):
        return "void", 1.0
    return "won", round(price, 3)


# ----------------------------------------------------------------------------- score corrections

async def record_score_change(session: AsyncSession, match_id: int, old: tuple[int, int], new: tuple[int, int],
                              source: str) -> None:
    """Keep a record of a score that changed after it was set (the newest results.score_changes_kept)."""
    log.warning("score of match %s changed from %s-%s to %s-%s (%s); re-deciding what depends on it", match_id,
                *old, *new, source, extra={"context": {"match_id": match_id, "old": list(old), "new": list(new),
                                                       "source": source}})
    row = await session.get(AppSetting, SCORE_CHANGES_KEY)
    changes = list((row.value or {}).get("changes", [])) if row and isinstance(row.value, dict) else []
    changes.append({"match_id": match_id, "old": list(old), "new": list(new), "source": source,
                    "at": datetime.now(UTC).isoformat()})
    value = {"changes": changes[-cfg("results.score_changes_kept"):]}
    statement = insert(AppSetting).values(key=SCORE_CHANGES_KEY, value=value)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                          set_={"value": statement.excluded.value}))


async def redecide(session: AsyncSession, match_ids: set[int]) -> dict[str, int]:
    """Open again what was decided on these matches' old scores, so the next settle decides it on the new ones:
    paper slips (real slips follow Stake's own result), leg results, and the forward test's scores and mock bets."""
    from backend.strategies.engine import REAL_MODES

    if not match_ids:
        return {}
    ids = sorted(match_ids)
    bets = (await session.execute(select(StrategyBet).where(
        StrategyBet.status.in_(["won", "lost", "void"]), StrategyBet.mode.not_in(REAL_MODES),
        StrategyBet.stake_order_id.is_(None)))).scalars().all()
    reopened = 0
    for bet in bets:
        legs = {int(leg["match_id"]) for leg in (bet.legs or [])} | {bet.match_id}
        if legs & match_ids:
            bet.status, bet.profit, bet.settled_at = "open", None, None
            reopened += 1
    legs = (await session.execute(select(BetLeg).where(BetLeg.match_id.in_(ids)))).scalars().all()
    for leg in legs:
        leg.status, leg.our_result, leg.decided_at = "open", None, None  # Stake's own result still wins (decide)
    forward = (await session.execute(select(ForwardPrediction).where(
        ForwardPrediction.match_id.in_(ids), ForwardPrediction.settled_at.is_not(None)))).scalars().all()
    for fp in forward:
        fp.settled_at, fp.outcome, fp.logloss_1x2, fp.correct_1x2 = None, None, None, None
    await session.flush()
    return {"slips_reopened": reopened, "legs_reopened": len(legs), "forward_reopened": len(forward)}


# ----------------------------------------------------------------------------- duplicate rows

def _match_references() -> list[tuple[str, str, list[list[str]]]]:
    """(table, column, unique column sets that include it) for every column with a foreign key to matches.id."""
    out = []
    for table in Base.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table.name != "matches" or table.name == "matches":
                continue
            column = fk.parent.name
            uniques = [[c.name for c in u.columns] for u in table.constraints
                       if isinstance(u, UniqueConstraint) and column in u.columns]
            uniques += [[c.name for c in i.columns] for i in table.indexes
                        if isinstance(i, Index) and i.unique and column in i.columns
                        and not i.dialect_options["postgresql"].get("where")]
            out.append((table.name, column, uniques))
    return out


async def merge_match(session: AsyncSession, drop_id: int, keep_id: int) -> dict[str, int]:
    """Move everything of match `drop_id` onto `keep_id` (predictions, bets, legs, prices, lineups, stats, provider
    mappings, slip legs), keep the score and kick-off it had if `keep_id` lacks them, then delete `drop_id`. A row
    that `keep_id` already has its own copy of (same unique key) is dropped, not doubled."""
    moved: dict[str, int] = {}
    for table, column, uniques in _match_references():
        for columns in uniques:
            others = [c for c in columns if c != column]
            same = " AND ".join(f"k.{c} IS NOT DISTINCT FROM d.{c}" for c in others) or "TRUE"
            await session.execute(text(
                f"DELETE FROM {table} d WHERE d.{column} = :drop AND EXISTS "
                f"(SELECT 1 FROM {table} k WHERE k.{column} = :keep AND {same})"), {"drop": drop_id, "keep": keep_id})
        result = await session.execute(text(f"UPDATE {table} SET {column} = :keep WHERE {column} = :drop"),
                                       {"keep": keep_id, "drop": drop_id})
        moved[table] = result.rowcount or 0
    result = await session.execute(text(
        "UPDATE provider_entity_mappings SET canonical_id = :keep, updated_at = now() "
        "WHERE entity_type = 'match' AND canonical_id = :drop"), {"keep": keep_id, "drop": drop_id})
    moved["mappings"] = result.rowcount or 0
    result = await session.execute(text("""
        UPDATE strategy_bets SET legs = (
            SELECT jsonb_agg(CASE WHEN (e->>'match_id')::bigint = :drop
                                  THEN jsonb_set(e, '{match_id}', to_jsonb(CAST(:keep AS bigint))) ELSE e END
                             ORDER BY n)
            FROM jsonb_array_elements(legs) WITH ORDINALITY AS t(e, n))
        WHERE jsonb_typeof(legs) = 'array'
          AND EXISTS (SELECT 1 FROM jsonb_array_elements(legs) e WHERE (e->>'match_id')::bigint = :drop)
    """), {"drop": drop_id, "keep": keep_id})
    moved["slip_legs"] = result.rowcount or 0
    drop, keep = await session.get(Match, drop_id), await session.get(Match, keep_id)
    if drop is not None and keep is not None:
        if keep.home_goals is None and drop.home_goals is not None:
            keep.home_goals, keep.away_goals, keep.status = drop.home_goals, drop.away_goals, drop.status
        keep.kickoff_at = keep.kickoff_at or drop.kickoff_at
        keep.stats = {**(drop.stats or {}), **(keep.stats or {}), "merged_from": drop_id}
        await session.delete(drop)
    await session.flush()
    log.warning("merged duplicate match %s into %s", drop_id, keep_id,
                extra={"context": {"drop_id": drop_id, "keep_id": keep_id, "moved": moved}})
    return moved

