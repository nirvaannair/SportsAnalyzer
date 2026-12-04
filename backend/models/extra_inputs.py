"""Model inputs from the API-Football Pro data and ClubElo, each its own switchable feature group.

  * af_players: player ratings and minutes from API-Football match details (af_player_matches):
      afp_rating_l5      team's minutes-weighted player rating, average over its last N matches
      afp_squad_rating   expected strength of the side: the regulars (most minutes lately), each rated
                         by his own recent ratings, shrunk toward the average rating
      afp_avail_rating   the same, with players API-Football lists as missing for this fixture replaced by
                         the next regulars (injuries / suspensions published before kickoff)
      afp_missing_share  share of the regulars' recent minutes belonging to the missing players
  * coach: from API-Football coach histories: days the current coach has been in charge (capped) and
    how many coaches started at the club in the year before the match.
  * clubelo: ClubElo's rating for each side as of the day before the match and the difference.
    Blank until settings say ClubElo's method was checked to be odds-free
    (collector.providers.clubelo.verified_odds_free).

Everything is point-in-time: a match only sees ratings, minutes, coach starts and Elo values from before
its date; injury lists are published before kickoff. Nothing here reads or uses bookmaker odds.
"""

from __future__ import annotations

import io
from bisect import bisect_left
from collections import Counter, deque
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg

AF_PLAYER_FEATURES: tuple[str, ...] = ("afp_rating_l5", "afp_squad_rating", "afp_avail_rating", "afp_missing_share")
COACH_FEATURES: tuple[str, ...] = ("coach_days", "coach_changes_year")
CLUBELO_SIDE_FEATURES: tuple[str, ...] = ("ce_elo",)
CLUBELO_MATCH_FEATURES: tuple[str, ...] = ("ce_elo_diff",)
EXTRA_SIDE_FEATURES: tuple[str, ...] = (*AF_PLAYER_FEATURES, *COACH_FEATURES, *CLUBELO_SIDE_FEATURES)
EXTRA_MATCH_FEATURES: tuple[str, ...] = CLUBELO_MATCH_FEATURES


def _sided(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{side}_{f}" for side in ("home", "away") for f in names)


EXTRA_GROUPS: dict[str, tuple[str, ...]] = {
    "af_players": _sided(AF_PLAYER_FEATURES),
    "coach": _sided(COACH_FEATURES),
    "clubelo": (*_sided(CLUBELO_SIDE_FEATURES), *CLUBELO_MATCH_FEATURES),
}
EXTRA_COLUMNS: tuple[str, ...] = tuple(c for cols in EXTRA_GROUPS.values() for c in cols)


# ---------------------------------------------------------------------------
# Loading (database -> plain frames)
# ---------------------------------------------------------------------------

async def _af_maps(session: AsyncSession) -> dict[str, dict[str, int]]:
    from backend.database.models import ProviderEntityMapping

    maps: dict[str, dict[str, int]] = {}
    for entity in ("match", "team"):
        rows = (await session.execute(
            select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.canonical_id).where(
                ProviderEntityMapping.provider_name == "api_football", ProviderEntityMapping.entity_type == entity,
                ProviderEntityMapping.canonical_id.is_not(None)))).all()
        maps[entity] = {str(k): int(v) for k, v in rows}
    return maps


async def load_af_players(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """One row per player per match: team_id (ours), date, player, minutes, rating."""
    from backend.database.models import AfPlayerMatch

    rows = (await session.execute(select(
        AfPlayerMatch.af_team_id, AfPlayerMatch.match_date, AfPlayerMatch.af_fixture_id, AfPlayerMatch.af_player_id,
        AfPlayerMatch.minutes, AfPlayerMatch.rating))).all()
    frame = pd.DataFrame(rows, columns=["af_team", "date", "fixture", "player", "minutes", "rating"])
    frame["team_id"] = frame["af_team"].astype(str).map(maps["team"])
    frame = frame.dropna(subset=["team_id"])
    frame["team_id"] = frame["team_id"].astype(int)
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.drop(columns=["af_team"])


async def load_af_missing(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """Players API-Football lists as missing for a fixture: (match_id, team_id, player)."""
    from backend.database.models import RawProviderObservation

    wanted = set(cfg("features.af_players.missing_types"))
    payloads = (await session.execute(select(RawProviderObservation.payload).where(
        RawProviderObservation.provider_name == "api_football", RawProviderObservation.endpoint == "injuries",
        RawProviderObservation.status.in_(("stored", "success"))))).scalars().all()
    records = set()
    for payload in payloads:
        for item in (payload or {}).get("response") or []:
            player = item.get("player") or {}
            if player.get("type") not in wanted or not player.get("id"):
                continue
            match_id = maps["match"].get(str((item.get("fixture") or {}).get("id") or ""))
            team_id = maps["team"].get(str((item.get("team") or {}).get("id") or ""))
            if match_id is not None and team_id is not None:
                records.add((match_id, team_id, int(player["id"])))
    return pd.DataFrame(sorted(records), columns=["match_id", "team_id", "player"])


async def load_coach_starts(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """When each coach started at each of our clubs (newest coach-history answer per club)."""
    from backend.database.models import RawProviderObservation

    rows = (await session.execute(select(RawProviderObservation.request_parameters, RawProviderObservation.payload)
                                  .where(RawProviderObservation.provider_name == "api_football",
                                         RawProviderObservation.endpoint == "coachs",
                                         RawProviderObservation.status.in_(("stored", "success")))
                                  .order_by(RawProviderObservation.received_at.desc()))).all()
    seen, records = set(), set()
    for params, payload in rows:
        af_team = str((params or {}).get("team") or "")
        if not af_team or af_team in seen or af_team not in maps["team"]:
            continue
        seen.add(af_team)
        for coach in (payload or {}).get("response") or []:
            for stint in coach.get("career") or []:
                if str((stint.get("team") or {}).get("id")) == af_team and stint.get("start"):
                    records.add((maps["team"][af_team], coach.get("id"), str(stint["start"])[:10]))
    frame = pd.DataFrame(sorted(records), columns=["team_id", "coach", "start"])
    frame["start"] = pd.to_datetime(frame["start"], errors="coerce")
    return frame.dropna(subset=["start"])


async def load_clubelo(session: AsyncSession) -> pd.DataFrame:
    """ClubElo history rows (team_id, from, to, elo) for clubs matched to ours; empty until verified."""
    from backend.collector.clubelo import load_ratings

    if not cfg("collector.providers.clubelo.verified_odds_free"):
        return pd.DataFrame(columns=["team_id", "from", "to", "elo"])
    return await load_ratings(session)


async def load_extra_inputs(session: AsyncSession) -> dict[str, pd.DataFrame]:
    maps = await _af_maps(session)
    return {"af_players": await load_af_players(session, maps), "af_missing": await load_af_missing(session, maps),
            "coaches": await load_coach_starts(session, maps), "clubelo": await load_clubelo(session)}


# ---------------------------------------------------------------------------
# Features (frames -> match_id + EXTRA_COLUMNS)
# ---------------------------------------------------------------------------

def _sides(matches: pd.DataFrame) -> pd.DataFrame:
    """One row per (match, side): match_id, side, team_id, date."""
    return pd.concat([
        matches[["match_id", "home_id", "date"]].rename(columns={"home_id": "team_id"}).assign(side="home"),
        matches[["match_id", "away_id", "date"]].rename(columns={"away_id": "team_id"}).assign(side="away"),
    ], ignore_index=True)


def _asof_before(targets: pd.DataFrame, values: pd.DataFrame, columns: list[str],
                 max_age_days: int | None = None) -> pd.DataFrame:
    """For each target (team_id, date): the team's latest `values` row dated strictly before it
    (and no older than max_age_days, when given)."""
    targets = targets.sort_values("date", kind="mergesort")
    values = values.sort_values("date", kind="mergesort")
    out = pd.merge_asof(targets, values[["team_id", "date", *columns]], on="date", by="team_id",
                        allow_exact_matches=False, direction="backward",
                        tolerance=pd.Timedelta(days=max_age_days) if max_age_days else None)
    return out


def _af_player_features(sides: pd.DataFrame, players: pd.DataFrame, missing: pd.DataFrame) -> pd.DataFrame:
    settings = cfg("features.af_players")
    out = sides[["match_id", "side"]].copy()
    for f in AF_PLAYER_FEATURES:
        out[f] = np.nan
    if players.empty:
        return out
    players = players.copy()
    players["minutes"] = players["minutes"].fillna(0).astype(float)
    rated = players.dropna(subset=["rating"])
    rated = rated[rated["minutes"] > 0]
    if rated.empty:
        return out
    prior = float(rated["rating"].mean())  # the average rating, from the data itself

    # Team rating per match (minutes-weighted), then the average over the last N matches.
    weighted = rated.assign(rm=rated["rating"] * rated["minutes"]).groupby(["team_id", "fixture", "date"])[
        ["rm", "minutes"]].sum().reset_index()
    weighted["team_rating"] = weighted["rm"] / weighted["minutes"]
    weighted = weighted.sort_values(["team_id", "date"], kind="mergesort")
    weighted["afp_rating_l5"] = weighted.groupby("team_id")["team_rating"].transform(
        lambda s: s.rolling(settings["team_window"], min_periods=1).mean())
    max_age = settings["max_age_days"]  # older player data says little about today's side
    rating_l5 = _asof_before(sides[["match_id", "side", "team_id", "date"]], weighted, ["afp_rating_l5"], max_age)

    # Each player's rated appearances (date order) for "rating as of a date".
    by_player: dict[int, tuple[list[Any], np.ndarray]] = {}
    for player, g in rated.sort_values("date", kind="mergesort").groupby("player", sort=False):
        by_player[int(player)] = (list(g["date"].values), np.concatenate([[0.0], np.cumsum(g["rating"].to_numpy())]))
    n_last, weight = settings["player_matches"], settings["prior_weight"]

    def player_rating(player: int, day: Any) -> float:
        dates, cum = by_player.get(player, ([], np.zeros(1)))
        i = bisect_left(dates, day)
        j = max(0, i - n_last)
        return float((cum[i] - cum[j] + prior * weight) / (i - j + weight))

    # The regulars after each team match: most minutes over the team's last `regular_matches` matches.
    team_matches = players.groupby(["team_id", "fixture", "date"]).apply(
        lambda g: dict(zip(g["player"].astype(int), g["minutes"], strict=True)), include_groups=False
    ).reset_index(name="mins").sort_values(["team_id", "date"], kind="mergesort")
    regulars_rows = []
    for team, g in team_matches.groupby("team_id", sort=False):
        window: deque = deque(maxlen=settings["regular_matches"])
        for day, mins in zip(g["date"], g["mins"], strict=True):
            window.append(mins)
            total: Counter = Counter()
            for m in window:
                total.update(m)
            regulars_rows.append({"team_id": team, "date": day, "regulars": total.most_common()})
    regulars = _asof_before(sides[["match_id", "side", "team_id", "date"]], pd.DataFrame(regulars_rows), ["regulars"],
                            max_age)

    missing_by = {(m, t): set(g["player"]) for (m, t), g in missing.groupby(["match_id", "team_id"])} \
        if not missing.empty else {}
    size = settings["xi_size"]
    squad, avail, share = [], [], []
    for match_id, team, day, ranked in zip(regulars["match_id"], regulars["team_id"], regulars["date"],
                                           regulars["regulars"], strict=True):
        if not isinstance(ranked, list) or not ranked:
            for column in (squad, avail, share):
                column.append(np.nan)
            continue
        day64 = np.datetime64(day, "ns")
        out_players = missing_by.get((match_id, team), set())
        top = [p for p, _ in ranked[:size]]
        available = [p for p, _ in ranked if p not in out_players][:size]
        top_minutes = sum(m for _, m in ranked[:size])
        squad.append(np.mean([player_rating(p, day64) for p in top]))
        avail.append(np.mean([player_rating(p, day64) for p in available]) if available else np.nan)
        lost = sum(m for p, m in ranked[:size] if p in out_players)
        share.append(lost / top_minutes if top_minutes else np.nan)
    regulars = regulars.assign(afp_squad_rating=squad, afp_avail_rating=avail, afp_missing_share=share)
    out = out[["match_id", "side"]].merge(rating_l5[["match_id", "side", "afp_rating_l5"]], on=["match_id", "side"],
                                          how="left")
    return out.merge(regulars[["match_id", "side", "afp_squad_rating", "afp_avail_rating", "afp_missing_share"]],
                     on=["match_id", "side"], how="left")


def _coach_features(sides: pd.DataFrame, coaches: pd.DataFrame) -> pd.DataFrame:
    settings = cfg("features.coach")
    out = sides[["match_id", "side"]].copy()
    out["coach_days"], out["coach_changes_year"] = np.nan, np.nan
    if coaches.empty:
        return out
    starts = {team: np.sort(g["start"].values) for team, g in coaches.groupby("team_id")}
    window = np.timedelta64(settings["changes_window_days"], "D")
    days, changes = [], []
    for team, day in zip(sides["team_id"], sides["date"], strict=True):
        s = starts.get(team)
        day64 = np.datetime64(day, "ns")
        i = 0 if s is None else int(np.searchsorted(s, day64, side="right"))  # coaches started by the match day
        if i == 0:
            days.append(np.nan)
            changes.append(np.nan)
            continue
        days.append(min(float((day64 - s[i - 1]) / np.timedelta64(1, "D")), float(settings["days_cap"])))
        changes.append(float(i - np.searchsorted(s, day64 - window, side="right")))
    out["coach_days"], out["coach_changes_year"] = days, changes
    return out


def _clubelo_features(sides: pd.DataFrame, ratings: pd.DataFrame) -> pd.DataFrame:
    out = sides[["match_id", "side"]].copy()
    out["ce_elo"] = np.nan
    if ratings.empty:
        return out
    lagged = sides[["match_id", "side", "team_id", "date"]].copy()
    lagged["date"] = lagged["date"] - pd.Timedelta(days=cfg("features.clubelo.lag_days"))
    values = ratings.rename(columns={"from": "date"})
    found = pd.merge_asof(lagged.sort_values("date"), values.sort_values("date")[["team_id", "date", "to", "elo"]],
                          on="date", by="team_id", direction="backward")
    found.loc[found["to"] < found["date"], "elo"] = np.nan  # a gap in the history: unknown
    return out.merge(found[["match_id", "side", "elo"]].rename(columns={"elo": "ce_elo"}), on=["match_id", "side"],
                     how="left", suffixes=("_x", "")).drop(columns=["ce_elo_x"])


def extra_features(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """match_id + EXTRA_COLUMNS for every match in `matches` (NaN where the data doesn't reach)."""
    sides = _sides(matches)
    sides["date"] = pd.to_datetime(sides["date"])
    per_side = sides[["match_id", "side"]]
    empty = pd.DataFrame()
    for part in (_af_player_features(sides, inputs.get("af_players", empty), inputs.get("af_missing", empty)),
                 _coach_features(sides, inputs.get("coaches", empty)),
                 _clubelo_features(sides, inputs.get("clubelo", empty))):
        per_side = per_side.merge(part, on=["match_id", "side"], how="left")
    wide = matches[["match_id"]].copy()
    for side in ("home", "away"):
        part = per_side[per_side["side"] == side].drop(columns=["side"])
        wide = wide.merge(part.rename(columns={c: f"{side}_{c}" for c in part.columns if c != "match_id"}),
                          on="match_id", how="left")
    wide["ce_elo_diff"] = wide["home_ce_elo"] - wide["away_ce_elo"]
    return wide[["match_id", *EXTRA_COLUMNS]]


def clubelo_csv(text: str) -> pd.DataFrame:
    """ClubElo's CSV answer (Rank, Club, Country, Level, Elo, From, To) as a frame."""
    if not text or not text.strip():
        return pd.DataFrame(columns=["Rank", "Club", "Country", "Level", "Elo", "From", "To"])
    return pd.read_csv(io.StringIO(text))
