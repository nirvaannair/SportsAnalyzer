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
  * af_stats: API-Football's match stats as form (every league and season since 2015/16): shots inside
    the box, all shots, possession and pass accuracy, for the team and conceded to its opponents,
    exponentially weighted over its earlier matches (names in settings features.af_stats.stats).
  * af_xg: expected goals (xG) for and against, and goals minus xG scored (finishing) and conceded
    (goalkeeping), exponentially weighted over earlier matches with xG (API-Football has xG from 2022/23).
  * af_absences: who the missing players are, not just how many: regulars (af_players) on API-Football's
    injury list for this fixture ruled out / doubtful, the minutes-weighted rating they take away and the
    best of them. Blank (unknown, not zero) in league seasons without injury lists.
  * af_lineup: the starting XI as announced (about an hour before kickoff): its players' ratings before the
    match, compared with the usual XI, and how many regulars are on the bench or not in the squad. Live
    predictions are made earlier than that, so the group is tested and reported but never kept
    (training.feature_groups.af_lineup.report_only) until confirmed lineups are fetched before kickoff.
  * bz_stats, bz_xg: the same kind of form from Bzzoiro's match stats (backend/collector/bzzoiro.py; free, every
    league from 2015/16, measured xG from 2021/22 in the top divisions), which go on after API-Football Pro ends. Its
    own figures only, never mixed with API-Football's: a group of each, and the auto-selection keeps what helps.
  * squad_strength, squad_change, team_quality: what is known days before kick-off (squads, transfers, last
    season's table and player stats), built in backend/models/prekickoff.py and loaded here with the rest.

Everything is point-in-time: a match only sees ratings, minutes, stats, coach starts and Elo values from
before its date; injury lists and lineups are published before kickoff. Nothing here reads or uses odds.
"""

from __future__ import annotations

import io
from bisect import bisect_left
from collections import deque
from operator import itemgetter
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.models.prekickoff import (
    PREKICKOFF_GROUPS,
    PREKICKOFF_SIDE_FEATURES,
    load_prekickoff_inputs,
    prekickoff_features,
)

AF_PLAYER_FEATURES: tuple[str, ...] = ("afp_rating_l5", "afp_squad_rating", "afp_avail_rating", "afp_missing_share")
COACH_FEATURES: tuple[str, ...] = ("coach_days", "coach_changes_year")
CLUBELO_SIDE_FEATURES: tuple[str, ...] = ("ce_elo",)
CLUBELO_MATCH_FEATURES: tuple[str, ...] = ("ce_elo_diff",)
AF_STATS_FEATURES: tuple[str, ...] = tuple(f"afs_{name}_{side}" for name in cfg("features.af_stats.stats")
                                           for side in ("for", "against"))
AF_XG_FEATURES: tuple[str, ...] = ("afx_xg_for", "afx_xg_against", "afx_finish", "afx_keep")
BZ_STATS_FEATURES: tuple[str, ...] = tuple(f"bzs_{name}_{side}" for name in cfg("features.bz_stats.stats")
                                           for side in ("for", "against"))
BZ_XG_FEATURES: tuple[str, ...] = ("bzx_xg_for", "bzx_xg_against", "bzx_finish", "bzx_keep")
AF_ABSENCE_FEATURES: tuple[str, ...] = ("afa_missing_n", "afa_doubtful_n", "afa_missing_quality", "afa_best_missing")
AF_LINEUP_FEATURES: tuple[str, ...] = ("afl_xi_rating", "afl_xi_vs_usual", "afl_regulars_benched")
EXTRA_SIDE_FEATURES: tuple[str, ...] = (*AF_PLAYER_FEATURES, *COACH_FEATURES, *CLUBELO_SIDE_FEATURES,
                                        *AF_STATS_FEATURES, *AF_XG_FEATURES, *AF_ABSENCE_FEATURES,
                                        *AF_LINEUP_FEATURES, *PREKICKOFF_SIDE_FEATURES, *BZ_STATS_FEATURES,
                                        *BZ_XG_FEATURES)
EXTRA_MATCH_FEATURES: tuple[str, ...] = CLUBELO_MATCH_FEATURES


def _sided(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{side}_{f}" for side in ("home", "away") for f in names)


EXTRA_GROUPS: dict[str, tuple[str, ...]] = {
    "af_players": _sided(AF_PLAYER_FEATURES),
    "coach": _sided(COACH_FEATURES),
    "clubelo": (*_sided(CLUBELO_SIDE_FEATURES), *CLUBELO_MATCH_FEATURES),
    "af_stats": _sided(AF_STATS_FEATURES),
    "af_xg": _sided(AF_XG_FEATURES),
    "af_absences": _sided(AF_ABSENCE_FEATURES),
    "af_lineup": _sided(AF_LINEUP_FEATURES),
    **PREKICKOFF_GROUPS,  # squad strength, squad changes, last season's quality (backend/models/prekickoff.py)
    "bz_stats": _sided(BZ_STATS_FEATURES),
    "bz_xg": _sided(BZ_XG_FEATURES),
}
EXTRA_COLUMNS: tuple[str, ...] = tuple(c for cols in EXTRA_GROUPS.values() for c in cols)
XG_KEY = "af_expected_goals"  # API-Football's xG in team_match_stats (a stat name, not a tunable)
BZ_XG_KEY = "bz_xg"  # Bzzoiro's measured xG in team_match_stats (backend/collector/bzzoiro.py; a stat name)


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
    """One row per player per match: team_id and match_id (ours; match_id NaN where the fixture isn't
    mapped), date, player, minutes, rating, started."""
    from backend.database.models import AfPlayerMatch

    rows = (await session.execute(select(
        AfPlayerMatch.af_team_id, AfPlayerMatch.match_date, AfPlayerMatch.af_fixture_id, AfPlayerMatch.af_player_id,
        AfPlayerMatch.minutes, AfPlayerMatch.rating, AfPlayerMatch.started))).all()
    frame = pd.DataFrame(rows, columns=["af_team", "date", "fixture", "player", "minutes", "rating", "started"])
    frame["team_id"] = frame["af_team"].astype(str).map(maps["team"])
    frame["match_id"] = frame["fixture"].astype(str).map(maps["match"])
    frame = frame.dropna(subset=["team_id"])
    frame["team_id"] = frame["team_id"].astype(int)
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.drop(columns=["af_team"])


async def load_af_missing(session: AsyncSession, maps: dict[str, dict[str, int]],
                          types: list[str] | None = None) -> pd.DataFrame:
    """Players API-Football lists for a fixture with one of `types` (default: the missing types):
    (match_id, team_id, player)."""
    from backend.database.models import RawProviderObservation

    wanted = set(types if types is not None else cfg("features.af_players.missing_types"))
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

    rows = (await session.execute(select(RawProviderObservation.request_parameters,
                                         func.coalesce(RawProviderObservation.confirmed_at,
                                                       RawProviderObservation.received_at),
                                         RawProviderObservation.payload)
                                  .where(RawProviderObservation.provider_name == "api_football",
                                         RawProviderObservation.endpoint == "coachs",
                                         RawProviderObservation.status.in_(("stored", "success")))
                                  .order_by(RawProviderObservation.received_at.desc()))).all()
    seen, records, fetched = set(), set(), {}
    for params, received_at, payload in rows:
        af_team = str((params or {}).get("team") or "")
        if not af_team or af_team in seen or af_team not in maps["team"]:
            continue
        seen.add(af_team)
        fetched[maps["team"][af_team]] = received_at
        for coach in (payload or {}).get("response") or []:
            for stint in coach.get("career") or []:
                if str((stint.get("team") or {}).get("id")) == af_team and stint.get("start"):
                    records.add((maps["team"][af_team], coach.get("id"), str(stint["start"])[:10]))
    frame = pd.DataFrame(sorted(records), columns=["team_id", "coach", "start"])
    frame["start"] = pd.to_datetime(frame["start"], errors="coerce")
    # When the club's history was fetched: a newer sacking can't be in an old answer (code review M3).
    frame["fetched"] = pd.to_datetime(frame["team_id"].map(fetched), utc=True).dt.tz_localize(None)
    return frame.dropna(subset=["start"])


async def load_clubelo(session: AsyncSession) -> pd.DataFrame:
    """ClubElo history rows (team_id, from, to, elo) for clubs matched to ours; empty until verified."""
    from backend.collector.clubelo import load_ratings

    if not cfg("collector.providers.clubelo.verified_odds_free"):
        return pd.DataFrame(columns=["team_id", "from", "to", "elo"])
    return await load_ratings(session)


async def load_af_team_stats(session: AsyncSession) -> pd.DataFrame:
    """API-Football team stats per (match, team) of ours: the stats named in features.af_stats.stats and
    xG (af_expected_goals). Rows without any of them are left out."""
    return await load_team_stats(session, [*cfg("features.af_stats.stats").values(), XG_KEY])


async def load_bz_team_stats(session: AsyncSession) -> pd.DataFrame:
    """Bzzoiro team stats per (match, team) of ours: the stats named in features.bz_stats.stats and measured xG."""
    return await load_team_stats(session, [*cfg("features.bz_stats.stats").values(), BZ_XG_KEY])


async def load_team_stats(session: AsyncSession, keys: list[str]) -> pd.DataFrame:
    """These stat keys per (match, team) from team_match_stats; rows without any of them are left out."""
    from sqlalchemy import text

    columns = ", ".join(f"(stats->>:k{i})::float AS c{i}" for i in range(len(keys)))
    rows = (await session.execute(text(
        f"SELECT match_id, team_id, {columns} FROM team_match_stats WHERE stats ?| :keys"),
        {"keys": keys, **{f"k{i}": k for i, k in enumerate(keys)}})).all()
    return pd.DataFrame(rows, columns=["match_id", "team_id", *keys])


async def load_extra_inputs(session: AsyncSession) -> dict[str, pd.DataFrame]:
    maps = await _af_maps(session)
    return {"af_players": await load_af_players(session, maps), "af_missing": await load_af_missing(session, maps),
            "af_doubtful": await load_af_missing(session, maps, list(cfg("features.af_absences.doubtful_types"))),
            "af_team_stats": await load_af_team_stats(session), "bz_team_stats": await load_bz_team_stats(session),
            "coaches": await load_coach_starts(session, maps), "clubelo": await load_clubelo(session),
            **await load_prekickoff_inputs(session, maps)}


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


def _day_numbers(dates: pd.Series) -> list[int]:
    """Whole days as plain numbers: thousands of lookups on dates are many times slower."""
    return (pd.to_datetime(dates).to_numpy(dtype="datetime64[D]").astype(int)).tolist()


def _player_sets(frame: pd.DataFrame) -> dict[tuple[int, int], set[int]]:
    """(match_id, team_id) -> players, from a (match_id, team_id, player) frame."""
    if frame is None or frame.empty:
        return {}
    return {(int(m), int(t)): set(g["player"].astype(int)) for (m, t), g in frame.groupby(["match_id", "team_id"])}


def _af_player_features(sides: pd.DataFrame, players: pd.DataFrame, missing: pd.DataFrame,
                        doubtful: pd.DataFrame | None = None, covered: set[int] | None = None) -> pd.DataFrame:
    """af_players, af_absences and af_lineup columns per (match, side).

    `covered` = matches in league seasons with injury lists: elsewhere the absence counts are unknown (NaN),
    not zero."""
    settings = cfg("features.af_players")
    out = sides[["match_id", "side"]].copy()
    for f in (*AF_PLAYER_FEATURES, *AF_ABSENCE_FEATURES, *AF_LINEUP_FEATURES):
        out[f] = np.nan
    if players.empty:
        return out
    players = players.copy()
    players["minutes"] = players["minutes"].fillna(0).astype(float)
    rated = players.dropna(subset=["rating"])
    rated = rated[rated["minutes"] > 0]
    if rated.empty:
        return out
    # The prior a player's rating is shrunk towards: the average of every rating before that day (from the data
    # itself, point-in-time; code review M12: it used to average every date, later ones included).
    by_day = rated.groupby("date")["rating"].agg(["sum", "count"]).sort_index()
    prior_dates = by_day.index.to_numpy(dtype="datetime64[ns]")
    prior_sum = np.concatenate([[0.0], np.cumsum(by_day["sum"].to_numpy())])
    prior_n = np.concatenate([[0], np.cumsum(by_day["count"].to_numpy())])

    def prior_at(day: Any) -> float:
        i = int(np.searchsorted(prior_dates, day, side="left"))
        return float(prior_sum[i] / prior_n[i]) if prior_n[i] else np.nan

    # Team rating per match (minutes-weighted), then the average over the last N matches.
    weighted = rated.assign(rm=rated["rating"] * rated["minutes"]).groupby(["team_id", "fixture", "date"])[
        ["rm", "minutes"]].sum().reset_index()
    weighted["team_rating"] = weighted["rm"] / weighted["minutes"]
    weighted = weighted.sort_values(["team_id", "date"], kind="mergesort")
    weighted["afp_rating_l5"] = weighted.groupby("team_id")["team_rating"].transform(
        lambda s: s.rolling(settings["team_window"], min_periods=1).mean())
    max_age = settings["max_age_days"]  # older player data says little about today's side
    rating_l5 = _asof_before(sides[["match_id", "side", "team_id", "date"]], weighted, ["afp_rating_l5"], max_age)

    # Each player's rated appearances (date order) for "rating as of a date": the days, and the ratings summed up.
    by_player: dict[int, tuple[list[int], list[float]]] = {}
    ordered = rated.sort_values("date", kind="mergesort")
    for player, day, value in zip(ordered["player"].astype(int).tolist(), _day_numbers(ordered["date"]),
                                  ordered["rating"].astype(float).tolist(), strict=True):
        days, cum = by_player.setdefault(player, ([], [0.0]))
        days.append(day)
        cum.append(cum[-1] + value)
    n_last, weight = settings["player_matches"], settings["prior_weight"]

    def player_rating(player: int, day: int, prior: float) -> float:
        """The average rating of the player's last matches before the day, pulled towards `prior` (prior_at the day)."""
        days, cum = by_player.get(player, ([], [0.0]))
        i = bisect_left(days, day)
        j = max(0, i - n_last)
        if prior != prior:  # no rating at all before that day
            return (cum[i] - cum[j]) / (i - j) if i > j else np.nan
        return (cum[i] - cum[j] + prior * weight) / (i - j + weight)

    # The regulars after each team match: most minutes over the team's last `regular_matches` matches.
    by_match: dict[tuple[Any, ...], dict[int, float]] = {}
    known = players.dropna(subset=["team_id", "fixture", "date"])
    for team, fixture, day, player, minutes in zip(*(known[c].tolist() for c in ("team_id", "fixture", "date")),
                                                   known["player"].astype(int).tolist(), known["minutes"].tolist(),
                                                   strict=True):
        by_match.setdefault((team, fixture, day), {})[player] = minutes
    team_matches = pd.DataFrame([(*key, mins) for key, mins in sorted(by_match.items(), key=lambda kv: kv[0])],
                                columns=["team_id", "fixture", "date", "mins"]).sort_values(["team_id", "date"],
                                                                                            kind="mergesort")
    regulars_rows = []
    for team, g in team_matches.groupby("team_id", sort=False):
        window: deque = deque(maxlen=settings["regular_matches"])
        for day, mins in zip(g["date"], g["mins"], strict=True):
            window.append(mins)
            total: dict[int, float] = {}
            for m in window:
                for player, minutes in m.items():
                    total[player] = total.get(player, 0) + minutes
            ranking = sorted(total.items(), key=itemgetter(1), reverse=True)  # ties: who appeared first
            regulars_rows.append({"team_id": team, "date": day, "regulars": ranking})
    regulars = _asof_before(sides[["match_id", "side", "team_id", "date"]], pd.DataFrame(regulars_rows), ["regulars"],
                            max_age)

    missing_by = _player_sets(missing)
    doubtful_by = _player_sets(doubtful) if doubtful is not None else {}
    covered = covered if covered is not None else set()
    starters_by: dict[tuple[int, int], set[int]] = {}
    if {"started", "match_id"} <= set(players.columns):
        started = players[players["started"].fillna(False).astype(bool) & players["match_id"].notna()]
        starters_by = _player_sets(started.assign(match_id=started["match_id"].astype(int)))
    size = settings["xi_size"]
    names = ("afp_squad_rating", "afp_avail_rating", "afp_missing_share", *AF_ABSENCE_FEATURES, *AF_LINEUP_FEATURES)
    values: dict[str, list[float]] = {name: [] for name in names}
    priors = {day: prior_at(np.datetime64(day, "ns")) for day in regulars["date"].unique()}
    for match_id, team, date, day, ranked in zip(regulars["match_id"], regulars["team_id"], regulars["date"],
                                                 _day_numbers(regulars["date"]), regulars["regulars"], strict=True):
        row = dict.fromkeys(names, np.nan)
        if isinstance(ranked, list) and ranked:
            prior = priors[date]
            out_players = missing_by.get((match_id, team), set())
            top = ranked[:size]
            rating = {p: player_rating(p, day, prior) for p, _ in top}
            available = [p for p, _ in ranked if p not in out_players][:size]
            top_minutes = sum(m for _, m in top)
            row["afp_squad_rating"] = float(np.mean(list(rating.values())))
            row["afp_avail_rating"] = np.mean([rating[p] if p in rating else player_rating(p, day, prior)
                                               for p in available]) if available else np.nan
            lost = sum(m for p, m in top if p in out_players)
            row["afp_missing_share"] = lost / top_minutes if top_minutes else np.nan
            if match_id in covered:  # absences: who the missing regulars are (rating above the average, playing time)
                gone = [(p, m) for p, m in top if p in out_players]
                row["afa_missing_n"] = float(len(gone))
                row["afa_doubtful_n"] = float(sum(p in doubtful_by.get((match_id, team), set()) for p, _ in top))
                row["afa_missing_quality"] = float(sum(m / top_minutes * (rating[p] - prior) for p, m in gone)) \
                    if top_minutes else np.nan
                row["afa_best_missing"] = float(max((rating[p] - prior for p, _ in gone), default=0.0))
            xi = starters_by.get((match_id, team))
            if xi:  # the announced starting XI vs the usual one
                row["afl_xi_rating"] = float(np.mean([player_rating(p, day, prior) for p in xi]))
                row["afl_xi_vs_usual"] = row["afl_xi_rating"] - row["afp_squad_rating"]
                row["afl_regulars_benched"] = float(sum(p not in xi for p, _ in top))
        for name in names:
            values[name].append(row[name])
    regulars = regulars.assign(**values)
    out = out[["match_id", "side"]].merge(rating_l5[["match_id", "side", "afp_rating_l5"]], on=["match_id", "side"],
                                          how="left")
    return out.merge(regulars[["match_id", "side", *names]], on=["match_id", "side"], how="left")


def _coach_features(sides: pd.DataFrame, coaches: pd.DataFrame) -> pd.DataFrame:
    settings = cfg("features.coach")
    out = sides[["match_id", "side"]].copy()
    out["coach_days"], out["coach_changes_year"] = np.nan, np.nan
    if coaches.empty:
        return out
    starts = {team: np.sort(g["start"].values) for team, g in coaches.groupby("team_id")}
    # A history fetched more than history_max_age_days before the match may miss a later change: unknown, not
    # "the same coach for ever longer" (Pro ended, code review M3). Histories fetched after the match cover it.
    fetched = (coaches.groupby("team_id")["fetched"].max().to_dict() if "fetched" in coaches else {})
    max_age = np.timedelta64(settings["history_max_age_days"], "D")
    window = np.timedelta64(settings["changes_window_days"], "D")
    days, changes = [], []
    for team, day in zip(sides["team_id"], sides["date"], strict=True):
        s = starts.get(team)
        day64 = np.datetime64(day, "ns")
        got = fetched.get(team)
        stale = got is not None and not pd.isna(got) and np.datetime64(got, "ns") + max_age < day64
        i = 0 if s is None or stale else int(np.searchsorted(s, day64, side="right"))  # coaches started by the day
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


def _ewm_before(grouped: Any, column: str, halflife: float) -> pd.Series:
    """Exponentially weighted average of the team's earlier values (missing ones skipped), shifted one
    match so a match never sees itself."""
    return grouped[column].transform(lambda s: s.ewm(halflife=halflife, ignore_na=True).mean().shift(1))


def _last_seen_before(grouped: Any, dates: pd.Series, present: pd.Series) -> pd.Series:
    """Date of the team's latest earlier match where `present` is true."""
    return dates.where(present).groupby(grouped.ngroup()).transform(lambda s: s.ffill().shift(1))


def form_features(matches: pd.DataFrame, stats: pd.DataFrame, *, named: dict[str, str], xg_key: str,
                  stat_prefix: str, xg_prefix: str, form: dict[str, Any], xg_settings: dict[str, Any]) -> pd.DataFrame:
    """Match-stats form and xG form per (match, side), from strictly earlier matches of the same team: each stat in
    `named` (column name -> stat key in team_match_stats) for and against, and xG for, against, goals minus xG
    scored (finishing) and conceded (goalkeeping). One provider's stats at a time (API-Football's af_ or Bzzoiro's
    bz_ keys), so figures counted differently never mix."""
    stats_columns = [f"{stat_prefix}_{name}_{side}" for name in named for side in ("for", "against")]
    xg_columns = [f"{xg_prefix}_{name}" for name in ("xg_for", "xg_against", "finish", "keep")]
    out_columns = ["match_id", "side", *stats_columns, *xg_columns]
    keys = [*named.values(), xg_key]
    if stats is None or stats.empty or not set(keys) <= set(stats.columns):
        return pd.DataFrame(columns=out_columns)
    stats = stats.groupby(["match_id", "team_id"], as_index=False)[keys].mean()
    long = pd.concat([
        matches[["match_id", "date", "home_id", "away_id", "home_goals", "away_goals"]].set_axis(
            ["match_id", "date", "team_id", "opp_id", "goals_for", "goals_against"], axis=1).assign(side="home"),
        matches[["match_id", "date", "away_id", "home_id", "away_goals", "home_goals"]].set_axis(
            ["match_id", "date", "team_id", "opp_id", "goals_for", "goals_against"], axis=1).assign(side="away"),
    ], ignore_index=True)
    long["date"] = pd.to_datetime(long["date"])
    long = long.merge(stats, on=["match_id", "team_id"], how="left").merge(
        stats.rename(columns={"team_id": "opp_id", **{k: f"{k}__opp" for k in keys}}), on=["match_id", "opp_id"],
        how="left")
    long = long.sort_values(["team_id", "date", "match_id"], kind="mergesort").reset_index(drop=True)
    long["finish"] = long["goals_for"] - long[xg_key]
    long["keep"] = long["goals_against"] - long[f"{xg_key}__opp"]
    grouped = long.groupby("team_id", sort=False)
    out = long[["match_id", "side"]].copy()
    for name, key in named.items():
        out[f"{stat_prefix}_{name}_for"] = _ewm_before(grouped, key, form["halflife_matches"])
        out[f"{stat_prefix}_{name}_against"] = _ewm_before(grouped, f"{key}__opp", form["halflife_matches"])
    for column, source in zip(xg_columns, (xg_key, f"{xg_key}__opp", "finish", "keep"), strict=True):
        out[column] = _ewm_before(grouped, source, xg_settings["halflife_matches"])
    # Stale form is unknown: the team's last match with these stats long ago (back from a lower division), or more
    # than max_missed_matches of its finished matches since then came without them. The second catches a frozen
    # feed within weeks (API-Football Pro ended, code review M3); history is back-filled, so training rows rarely
    # miss any.
    finished = long["goals_for"].notna().astype(int)
    finished_before = finished.groupby(grouped.ngroup()).cumsum() - finished
    for columns, present, settings in (
            (stats_columns, long[list(named.values())].notna().any(axis=1), form),
            (xg_columns, long[xg_key].notna(), xg_settings)):
        last = _last_seen_before(grouped, long["date"], present)
        through = (finished_before + finished).where(present).astype(float)
        through_last = through.groupby(grouped.ngroup()).transform(lambda s: s.ffill().shift(1))
        missed = finished_before - through_last
        stale = (last.isna() | ((long["date"] - last) > pd.Timedelta(days=settings["max_age_days"]))
                 | (missed > settings["max_missed_matches"]))
        out.loc[stale.to_numpy(), columns] = np.nan
    return out[out_columns]


def _af_form_features(matches: pd.DataFrame, stats: pd.DataFrame) -> pd.DataFrame:
    """af_stats and af_xg columns per (match, side) from API-Football's stats."""
    return form_features(matches, stats, named=dict(cfg("features.af_stats.stats")), xg_key=XG_KEY,
                         stat_prefix="afs", xg_prefix="afx", form=cfg("features.af_stats"),
                         xg_settings=cfg("features.af_xg"))


def _bz_form_features(matches: pd.DataFrame, stats: pd.DataFrame) -> pd.DataFrame:
    """bz_stats and bz_xg columns per (match, side) from Bzzoiro's stats."""
    return form_features(matches, stats, named=dict(cfg("features.bz_stats.stats")), xg_key=BZ_XG_KEY,
                         stat_prefix="bzs", xg_prefix="bzx", form=cfg("features.bz_stats"),
                         xg_settings=cfg("features.bz_xg"))


def injury_covered(matches: pd.DataFrame, *lists: pd.DataFrame) -> set[int]:
    """Matches whose league season had an injury list naming someone on the match day or within
    features.injury_cover_days before it: there, a team with nobody listed has nobody out (zero). Elsewhere (before
    the lists start, or once they stop, e.g. after the Pro plan ends) it is unknown. Only lists up to the match day
    count, so training rows don't know more than a live prediction would (code review M12)."""
    listed = set().union(*(set(f["match_id"].astype(int)) for f in lists if f is not None and not f.empty))
    if not listed:
        return set()
    days = matches[["match_id", "league", "season", "date"]].copy()
    days["date"] = pd.to_datetime(days["date"])
    seen = days.loc[days["match_id"].isin(listed), ["league", "season", "date"]].drop_duplicates()
    seen = seen.rename(columns={"date": "listed"}).assign(date=lambda f: f["listed"]).sort_values("date")
    found = pd.merge_asof(days.sort_values("date"), seen, on="date", by=["league", "season"], direction="backward")
    window = pd.Timedelta(days=cfg("features.injury_cover_days"))
    return set(found.loc[(found["date"] - found["listed"]) <= window, "match_id"].astype(int))


def extra_features(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """match_id + EXTRA_COLUMNS for every match in `matches` (NaN where the data doesn't reach)."""
    sides = _sides(matches)
    sides["date"] = pd.to_datetime(sides["date"])
    per_side = sides[["match_id", "side"]]
    empty = pd.DataFrame()
    covered = injury_covered(matches, inputs.get("af_missing", empty), inputs.get("af_doubtful", empty)) \
        if {"league", "season"} <= set(matches.columns) else set()
    for part in (_af_player_features(sides, inputs.get("af_players", empty), inputs.get("af_missing", empty),
                                     inputs.get("af_doubtful", empty), covered),
                 _af_form_features(matches, inputs.get("af_team_stats", empty)),
                 _bz_form_features(matches, inputs.get("bz_team_stats", empty)),
                 _coach_features(sides, inputs.get("coaches", empty)),
                 _clubelo_features(sides, inputs.get("clubelo", empty)),
                 prekickoff_features(matches, inputs)):
        per_side = per_side.merge(part, on=["match_id", "side"], how="left")
    wide = matches[["match_id"]].copy()
    for side in ("home", "away"):
        part = per_side[per_side["side"] == side].drop(columns=["side"])
        wide = wide.merge(part.rename(columns={c: f"{side}_{c}" for c in part.columns if c != "match_id"}),
                          on="match_id", how="left")
    gap = (wide["home_ce_elo"] - wide["away_ce_elo"]).rename("ce_elo_diff")
    return pd.concat([wide, gap], axis=1)[["match_id", *EXTRA_COLUMNS]]


def clubelo_csv(text: str) -> pd.DataFrame:
    """ClubElo's CSV answer (Rank, Club, Country, Level, Elo, From, To) as a frame."""
    if not text or not text.strip():
        return pd.DataFrame(columns=["Rank", "Club", "Country", "Level", "Elo", "From", "To"])
    return pd.read_csv(io.StringIO(text))
