"""Chances created: what each side's attempts in a match were worth, in goals. Football data only, never odds.

A score says little about how well a side played: goals are few, and luck decides many of them. Shots on target, big
chances and measured expected goals (xG) say more about what comes next. This turns them into one number per side:

1. What a shot on target and a big chance are worth is learned from our own results: a least-squares fit of the goals
   scored (no weight below zero). Each season uses weights fitted on matches played before that season began, so a
   match's number never depends on later matches.
2. Measured xG, where a provider has it, is averaged in (features.chances.xg_share).
3. The number the models use is features.chances.weight x those chances + the rest x the goals scored: goals keep what
   the counts can't see, such as finishing. A match without match stats counts as its goals.

Used by the team ratings (features.created_ratings), the Dixon-Coles goals model and the regression model, which learns
from these numbers instead of goals alone.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import nnls
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.models.data import load_matches

STATS: tuple[str, ...] = ("on_target", "big_chances", "xg")


async def load_attempts(session: AsyncSession) -> pd.DataFrame:
    """Per (match, team): STATS from the providers' match stats. features.chances.stats lists each one's stat names,
    the first with a value wins."""
    from backend.models.extra_inputs import load_team_stats

    names = {stat: list(cfg("features.chances.stats")[stat]) for stat in STATS}
    raw = await load_team_stats(session, sorted({key for keys in names.values() for key in keys}))
    out = raw[["match_id", "team_id"]].copy()
    for stat, keys in names.items():
        out[stat] = raw[keys].bfill(axis=1).iloc[:, 0].astype(float)
    return out


async def load_rated_matches(session: AsyncSession) -> pd.DataFrame:
    """load_matches plus data.CREATED_COLUMNS: what the team ratings and the models are fitted on."""
    return add_created(await load_matches(session), await load_attempts(session))


def _numbers(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)


def _weights(counts: np.ndarray, goals: np.ndarray, rows: np.ndarray) -> np.ndarray | None:
    """[constant, value of one of each count] from the known rows; None with fewer than features.chances.min_rows."""
    rows = rows & np.isfinite(goals) & np.isfinite(counts).all(axis=1)
    if rows.sum() < cfg("features.chances.min_rows"):
        return None
    return nnls(np.column_stack([np.ones(rows.sum()), counts[rows]]), goals[rows])[0]


def chance_goals(on_target: np.ndarray, big: np.ndarray, goals: np.ndarray, season: np.ndarray,
                 date: np.ndarray) -> np.ndarray:
    """What the attempts of each row (one side of one match) were worth in goals; NaN where unknown. With big chances
    where they were counted, else from shots on target alone."""
    worth = np.full(len(goals), np.nan)
    for one in np.unique(season):
        rows = season == one
        earlier = date < date[rows].min()
        for counts in (np.column_stack([on_target]), np.column_stack([on_target, big])):  # the fuller one wins
            weights = _weights(counts, goals, earlier)
            if weights is None:
                continue
            value = weights[0] + counts[rows] @ weights[1:]
            worth[rows] = np.where(np.isfinite(value), value, worth[rows])
    return worth


def add_created(matches: pd.DataFrame, attempts: pd.DataFrame | None = None) -> pd.DataFrame:
    """`matches` with data.CREATED_COLUMNS (NaN until played). `attempts` comes from load_attempts; without it, or where a
    provider has nothing, football-data's own shots on target are used, and else the goals alone."""
    known = {}
    for side in ("home", "away"):
        stats = pd.DataFrame(index=range(len(matches)), columns=list(STATS), dtype=float)
        if attempts is not None and not attempts.empty:
            keys = pd.MultiIndex.from_arrays([matches["match_id"], matches[f"{side}_id"]])
            stats = attempts.set_index(["match_id", "team_id"])[list(STATS)].reindex(keys)
        shots = _numbers(matches, f"{side}_shots_target")
        known[side] = {**{s: stats[s].to_numpy(dtype=float) for s in STATS}, "goals": _numbers(matches, f"{side}_goals")}
        known[side]["on_target"] = np.where(np.isfinite(shots), shots, known[side]["on_target"])

    def both(name: str) -> np.ndarray:
        return np.concatenate([known["home"][name], known["away"][name]])

    goals, xg = both("goals"), both("xg")
    played = np.tile((matches["status"] == "finished").to_numpy(), 2)
    goals = np.where(played, goals, np.nan)
    worth = chance_goals(both("on_target"), both("big_chances"), goals, np.tile(matches["season"].to_numpy(), 2),
                         np.tile(matches["date"].to_numpy(dtype="datetime64[ns]"), 2))
    share, weight = cfg("features.chances.xg_share"), cfg("features.chances.weight")
    worth = np.where(np.isfinite(xg), np.where(np.isfinite(worth), (1 - share) * worth + share * xg, xg), worth)
    created = np.where(np.isfinite(worth), weight * worth + (1 - weight) * goals, goals)
    n = len(matches)
    return matches.assign(home_created=created[:n], away_created=created[n:])
