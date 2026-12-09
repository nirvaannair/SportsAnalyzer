"""Model inputs known days before kick-off: each club's squad, how it changed, and how good the club was last season.

Model review §3.2 and §8: most of the gap to the bookmakers is already there days before kick-off, so the market
knows something about squads and longer-term quality that recent results don't show. Three switchable groups, all
from API-Football Pro data (collected for every season since collector.providers.api_football.first_season):

  * squad_strength: the club's squad on the match day, rated by its players' PREVIOUS-season stats in our leagues
    (af_player_seasons): the best features.squad.players of them by last season's minutes ->
      sq_rating     minutes-weighted rating, each player's rating shrunk toward last season's average rating
      sq_ga90       goals + assists per 90 minutes
      sq_games      last season's games played (minutes / 90) per player (a missing place counts 0: unknown depth)
      sq_top_tier   share of those minutes played in a top division
  * squad_change: arrivals and departures since the club's last match of the previous season (or over the last
    features.squad.change_window_days) ->
      sqc_in_n / sqc_out_n    players with at least features.squad.min_minutes last season who arrived / left
      sqc_net_games           their last-season games, arrivals minus departures
      sqc_net_quality         the same weighted by rating above last season's average
      sqc_kept_share          share of the club's own minutes last season whose players are still there
  * team_quality: last season's league table (af_standings) and xG (team_match_stats) ->
      tq_ppg, tq_gd_pg, tq_rank_share, tq_venue_ppg (home record for the home side, away record for the away side),
      tq_xg_pg, tq_xga_pg, tq_ppg_prev2 (the season before), tq_division_change (+1 promoted, -1 relegated, 0 same)

Who is in the squad on day D: every player with stats in our leagues last season starts at the club where he played
most minutes; then each dated move up to D applies in order: transfers (raw `transfers` answers, the transfer's own
date) and squad lists (raw `players/squads` answers, from features.squad.squad_list_lag_days after the day they were
first seen, received_at). Training rows and live rows are built the same way (model review ML 1).

Point in time:
  * season totals are end-of-season figures, so a match only uses the previous season's (and, for tq_ppg_prev2, the
    one before), and only once they are final: player totals fetched after that league-season's last match
    (raw `players` answers' fetch times), standings updated by API-Football on or after it. After API-Football Pro
    ends (2027-01-04) the 2026/27 totals stay mid-season, so 2027/28 matches get blanks and auto-selection drops the
    groups (live_coverage);
  * transfers and squad lists only count when dated on or before the match day;
  * a club whose transfer list was last fetched more than features.squad.transfers_max_age_days before the match
    has an unknown squad (blank): a frozen list would miss new signings.
Nothing here reads or uses odds.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg

SQUAD_STRENGTH_FEATURES: tuple[str, ...] = ("sq_rating", "sq_ga90", "sq_games", "sq_top_tier")
SQUAD_CHANGE_FEATURES: tuple[str, ...] = ("sqc_in_n", "sqc_out_n", "sqc_net_games", "sqc_net_quality",
                                          "sqc_kept_share")
TEAM_QUALITY_FEATURES: tuple[str, ...] = ("tq_ppg", "tq_gd_pg", "tq_rank_share", "tq_venue_ppg", "tq_xg_pg",
                                          "tq_xga_pg", "tq_ppg_prev2", "tq_division_change")
PREKICKOFF_SIDE_FEATURES: tuple[str, ...] = (*SQUAD_STRENGTH_FEATURES, *SQUAD_CHANGE_FEATURES, *TEAM_QUALITY_FEATURES)
ELSEWHERE = -1  # a move to a club outside our leagues
XG_KEY = "af_expected_goals"  # API-Football's xG in team_match_stats (a stat name, not a tunable)


def _sided(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{side}_{f}" for side in ("home", "away") for f in names)


PREKICKOFF_GROUPS: dict[str, tuple[str, ...]] = {
    "squad_strength": _sided(SQUAD_STRENGTH_FEATURES),
    "squad_change": _sided(SQUAD_CHANGE_FEATURES),
    "team_quality": _sided(TEAM_QUALITY_FEATURES),
}


def _leagues() -> dict[int, dict[str, Any]]:
    """API-Football league id -> our league code, tier and country."""
    return {int(lg["api_football"]): {"league": lg["code"], "tier": int(lg["tier"]), "country": lg.get("country")}
            for lg in cfg("leagues") if lg.get("api_football")}


def _naive(values: Any) -> pd.Series:
    """Timestamps as naive UTC (match dates are naive)."""
    stamps = pd.to_datetime(pd.Series(values), utc=True, errors="coerce")
    return stamps.dt.tz_localize(None)


# ---------------------------------------------------------------------------
# Loading (database -> plain frames)
# ---------------------------------------------------------------------------

async def load_player_seasons(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """One row per player, club and league-season with minutes: player, team_id (ours; NaN for a club we don't
    track), league, tier, season, minutes, rating, goals, assists."""
    from backend.database.models import AfPlayerSeason

    rows = (await session.execute(select(
        AfPlayerSeason.af_player_id, AfPlayerSeason.af_team_id, AfPlayerSeason.af_league_id, AfPlayerSeason.season,
        AfPlayerSeason.minutes, AfPlayerSeason.rating, AfPlayerSeason.stats["goals_total"].astext,
        AfPlayerSeason.stats["goals_assists"].astext).where(AfPlayerSeason.minutes > 0))).all()
    frame = pd.DataFrame(rows, columns=["player", "af_team", "af_league", "season", "minutes", "rating", "goals",
                                        "assists"])
    leagues = _leagues()
    frame = frame[frame["af_league"].isin(list(leagues))].copy()
    frame["league"] = frame["af_league"].map(lambda i: leagues[int(i)]["league"])
    frame["tier"] = frame["af_league"].map(lambda i: leagues[int(i)]["tier"])
    frame["team_id"] = frame["af_team"].astype(str).map(maps["team"])
    for column in ("minutes", "rating", "goals", "assists"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.drop(columns=["af_team", "af_league"]).reset_index(drop=True)


async def load_player_season_fetches(session: AsyncSession) -> pd.DataFrame:
    """When each league-season's player totals were last fetched (league, season, fetched): the oldest of its pages'
    latest fetches, so totals count as final only when every page was fetched after the season ended."""
    from backend.database.models import RawProviderObservation

    rows = (await session.execute(
        select(RawProviderObservation.request_parameters,
               func.max(func.coalesce(RawProviderObservation.confirmed_at, RawProviderObservation.received_at)))
        .where(RawProviderObservation.provider_name == "api_football", RawProviderObservation.endpoint == "players",
               RawProviderObservation.status.in_(("stored", "success")))
        .group_by(RawProviderObservation.request_parameters))).all()
    leagues = _leagues()
    records = []
    for params, fetched in rows:
        params = params or {}
        try:
            league, season = int(params.get("league")), int(params.get("season"))
        except (TypeError, ValueError):
            continue
        if league in leagues:
            records.append((leagues[league]["league"], season, fetched))
    frame = pd.DataFrame(records, columns=["league", "season", "fetched"])
    frame["fetched"] = _naive(frame["fetched"]).to_numpy()
    return frame.groupby(["league", "season"], as_index=False)["fetched"].min()


async def load_transfers(session: AsyncSession, maps: dict[str, dict[str, int]]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(transfers, transfer lists) from the newest `transfers` answer per club of ours.

    transfers: player, date (the transfer's own date), team_id (ours, or ELSEWHERE for a club we don't track) the
    player joined. transfer lists: team_id, fetched (when the club's list was last fetched)."""
    from backend.database.models import RawProviderObservation

    rows = (await session.execute(
        select(RawProviderObservation.id, RawProviderObservation.request_parameters,
               func.coalesce(RawProviderObservation.confirmed_at, RawProviderObservation.received_at))
        .where(RawProviderObservation.provider_name == "api_football", RawProviderObservation.endpoint == "transfers",
               RawProviderObservation.status.in_(("stored", "success")))
        .order_by(RawProviderObservation.received_at.desc()))).all()
    newest: dict[str, tuple[Any, Any]] = {}
    for raw_id, params, fetched in rows:
        club = str((params or {}).get("team") or "")
        if club in maps["team"] and club not in newest:
            newest[club] = (raw_id, fetched)
    lists = pd.DataFrame([(maps["team"][c], f) for c, (_, f) in newest.items()], columns=["team_id", "fetched"])
    lists["fetched"] = _naive(lists["fetched"]).to_numpy()
    records: set[tuple[int, str, int]] = set()
    ids = [raw_id for raw_id, _ in newest.values()]
    for start in range(0, len(ids), cfg("features.squad.load_batch")):
        payloads = (await session.execute(select(RawProviderObservation.payload).where(
            RawProviderObservation.id.in_(ids[start:start + cfg("features.squad.load_batch")])))).scalars().all()
        for payload in payloads:
            for item in (payload or {}).get("response") or []:
                player = (item.get("player") or {}).get("id")
                if not player:
                    continue
                for move in item.get("transfers") or []:
                    day = str(move.get("date") or "")[:10]
                    joined = str((((move.get("teams") or {}).get("in")) or {}).get("id") or "")
                    if day:
                        records.add((int(player), day, maps["team"].get(joined, ELSEWHERE)))
    transfers = pd.DataFrame(sorted(records), columns=["player", "date", "team_id"])
    transfers["date"] = pd.to_datetime(transfers["date"], errors="coerce")
    return transfers.dropna(subset=["date"]).reset_index(drop=True), lists


async def load_squad_lists(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """Every `players/squads` answer as (player, team_id, received): the club's squad as first seen at `received`."""
    from backend.database.models import RawProviderObservation

    rows = (await session.execute(
        select(RawProviderObservation.received_at, RawProviderObservation.payload)
        .where(RawProviderObservation.provider_name == "api_football",
               RawProviderObservation.endpoint == "players/squads",
               RawProviderObservation.status.in_(("stored", "success"))))).all()
    records = []
    for received_at, payload in rows:
        for block in (payload or {}).get("response") or []:
            team = maps["team"].get(str((block.get("team") or {}).get("id") or ""))
            if team is None:
                continue
            records += [(int(p["id"]), team, received_at) for p in block.get("players") or [] if p.get("id")]
    frame = pd.DataFrame(records, columns=["player", "team_id", "received"])
    frame["received"] = _naive(frame["received"]).to_numpy()
    return frame


async def load_standings(session: AsyncSession, maps: dict[str, dict[str, int]]) -> pd.DataFrame:
    """League tables: league, tier, country, season, group, team_id, rank, points, played, goal_diff, home_points,
    home_played, away_points, away_played, updated (API-Football's own update time of the table)."""
    from backend.database.models import AfStanding

    rows = (await session.execute(select(
        AfStanding.af_league_id, AfStanding.season, AfStanding.group_name, AfStanding.af_team_id, AfStanding.rank,
        AfStanding.points, AfStanding.played, AfStanding.goal_diff, AfStanding.home, AfStanding.away,
        AfStanding.provider_updated_at))).all()
    leagues = _leagues()
    records = []
    for league, season, group, af_team, rank, points, played, goal_diff, home, away, updated in rows:
        team = maps["team"].get(str(af_team))
        if team is None or int(league) not in leagues:
            continue
        venue = {}
        for name, record in (("home", home or {}), ("away", away or {})):
            won, drawn = record.get("won"), record.get("drawn")
            venue[f"{name}_points"] = None if won is None or drawn is None else 3 * won + drawn
            venue[f"{name}_played"] = record.get("played")
        records.append({**leagues[int(league)], "season": int(season), "group": group, "team_id": team, "rank": rank,
                        "points": points, "played": played, "goal_diff": goal_diff, **venue, "updated": updated})
    frame = pd.DataFrame(records, columns=["league", "tier", "country", "season", "group", "team_id", "rank", "points",
                                           "played", "goal_diff", "home_points", "home_played", "away_points",
                                           "away_played", "updated"])
    frame["updated"] = _naive(frame["updated"]).to_numpy()
    return frame


async def load_prekickoff_inputs(session: AsyncSession, maps: dict[str, dict[str, int]]) -> dict[str, pd.DataFrame]:
    transfers, lists = await load_transfers(session, maps)
    return {"player_seasons": await load_player_seasons(session, maps),
            "player_season_fetches": await load_player_season_fetches(session),
            "transfers": transfers, "transfer_lists": lists,
            "squad_lists": await load_squad_lists(session, maps),
            "standings": await load_standings(session, maps)}


# ---------------------------------------------------------------------------
# Features (frames -> per (match, side) columns)
# ---------------------------------------------------------------------------

def _side_rows(matches: pd.DataFrame) -> pd.DataFrame:
    """One row per (match, side): match_id, side, team_id, date, season, tier."""
    keep = ["match_id", "date", "season", "tier"]
    out = pd.concat([
        matches[[*keep, "home_id"]].rename(columns={"home_id": "team_id"}).assign(side="home"),
        matches[[*keep, "away_id"]].rename(columns={"away_id": "team_id"}).assign(side="away"),
    ], ignore_index=True)
    out["date"] = pd.to_datetime(out["date"])
    return out


def _last_days(matches: pd.DataFrame) -> tuple[dict[tuple[str, int], pd.Timestamp], dict[tuple[int, int], pd.Timestamp],
                                               dict[int, pd.Timestamp], dict[int, pd.Timestamp]]:
    """(last match of each league-season, each club's last match of each season, each season's last match and first
    match), from finished matches (first match: any match)."""
    done = matches[matches["status"] == "finished"]
    league_last = {(str(k[0]), int(k[1])): v for k, v in done.groupby(["league", "season"])["date"].max().items()}
    sides = pd.concat([done[["home_id", "season", "date"]].rename(columns={"home_id": "team"}),
                       done[["away_id", "season", "date"]].rename(columns={"away_id": "team"})])
    team_last = {(int(k[0]), int(k[1])): v for k, v in sides.groupby(["team", "season"])["date"].max().items()}
    season_last = {int(k): v for k, v in done.groupby("season")["date"].max().items()}
    season_first = {int(k): v for k, v in matches.groupby("season")["date"].min().items()}
    return league_last, team_last, season_last, season_first


def final_seasons(totals: pd.DataFrame, fetches: pd.DataFrame,
                  league_last: dict[tuple[str, int], pd.Timestamp]) -> set[int]:
    """Seasons whose player totals are final in every league that has them: each league-season fetched on or after
    its last match. A league-season without a known fetch is not final."""
    fetched = {(str(r.league), int(r.season)): r.fetched for r in fetches.itertuples(index=False)} \
        if fetches is not None and not fetches.empty else {}
    out = set()
    for season, rows in totals.groupby("season"):
        ok = True
        for league in rows["league"].unique():
            got, last = fetched.get((str(league), int(season))), league_last.get((str(league), int(season)))
            if got is None or pd.isna(got) or (last is not None and pd.Timestamp(got).normalize() < last):
                ok = False
                break
        if ok:
            out.add(int(season))
    return out


def _player_table(totals: pd.DataFrame, season: int, prior_minutes: float) -> tuple[pd.DataFrame, pd.DataFrame, float]:
    """For one season's totals: per player (minutes, rating shrunk toward the season's average, goals + assists,
    top-division minutes, main club), per (player, club) minutes, and the season's average rating."""
    rows = totals[totals["season"] == season]
    rated = rows["rating"].notna() & (rows["minutes"] > 0)
    rows = rows.assign(rm=(rows["rating"] * rows["minutes"]).where(rated, 0.0),
                       rmin=rows["minutes"].where(rated, 0.0),
                       top=rows["minutes"].where(rows["tier"] == 1, 0.0),
                       ga=rows["goals"].fillna(0.0) + rows["assists"].fillna(0.0))
    prior = float(rows["rm"].sum() / rows["rmin"].sum()) if rows["rmin"].sum() > 0 else np.nan
    table = rows.groupby("player")[["minutes", "rm", "rmin", "top", "ga"]].sum()
    if np.isnan(prior):
        table["rating"] = np.nan
    else:
        table["rating"] = (table["rm"] + prior * prior_minutes) / (table["rmin"] + prior_minutes)
    clubs = rows.dropna(subset=["team_id"]).groupby(["player", "team_id"], as_index=False)["minutes"].sum()
    clubs["team_id"] = clubs["team_id"].astype(int)
    main = clubs.sort_values(["player", "minutes", "team_id"], ascending=[True, False, True]).drop_duplicates("player")
    table["main"] = main.set_index("player")["team_id"].reindex(table.index).fillna(ELSEWHERE).astype(int)
    return table, clubs, prior


def _moves(inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Every dated move: player, date (counts from that day on), team_id; transfers first on the same day."""
    lag = pd.Timedelta(days=cfg("features.squad.squad_list_lag_days"))
    parts = []
    transfers = inputs.get("transfers")
    if transfers is not None and not transfers.empty:
        parts.append(transfers[["player", "date", "team_id"]].assign(order=0))
    squads = inputs.get("squad_lists")
    if squads is not None and not squads.empty and cfg("features.squad.use_squad_lists"):
        parts.append(squads.assign(date=pd.to_datetime(squads["received"]).dt.normalize() + lag)[
            ["player", "date", "team_id"]].assign(order=1))
    if not parts:
        return pd.DataFrame(columns=["player", "date", "team_id", "order"])
    moves = pd.concat(parts, ignore_index=True)
    moves["date"] = pd.to_datetime(moves["date"])
    moves["team_id"] = moves["team_id"].astype(int)
    return moves.sort_values(["player", "date", "order"], kind="mergesort").reset_index(drop=True)


def _squad_features(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """squad_strength and squad_change columns per (match, side)."""
    names = (*SQUAD_STRENGTH_FEATURES, *SQUAD_CHANGE_FEATURES)
    sides = _side_rows(matches)
    out = sides[["match_id", "side"]].copy()
    values = {name: np.full(len(sides), np.nan) for name in names}
    totals = inputs.get("player_seasons")
    if totals is None or totals.empty:
        return out.assign(**values)
    settings = cfg("features.squad")
    size, prior_minutes, min_minutes = int(settings["players"]), float(settings["prior_minutes"]), settings["min_minutes"]
    window = int(settings["change_window_days"])
    max_age = pd.Timedelta(days=settings["transfers_max_age_days"])
    league_last, team_last, season_last, season_first = _last_days(matches)
    final = final_seasons(totals, inputs.get("player_season_fetches"), league_last)
    lists = inputs.get("transfer_lists")
    fetched = dict(zip(lists["team_id"].astype(int), lists["fetched"], strict=True)) \
        if lists is not None and not lists.empty else {}
    moves = _moves(inputs)
    for season, season_sides in sides.groupby("season"):
        season = int(season)
        if season - 1 not in final or season - 1 not in season_first:
            continue
        table, clubs, prior = _player_table(totals, season - 1, prior_minutes)
        # moves from the start of last season (earlier ones are already in last season's totals) to this season's end
        span = moves[(moves["date"] > season_first[season - 1]) & (moves["date"] <= season_sides["date"].max())
                     & moves["player"].isin(table.index)]
        timeline = {int(p): (g["date"].to_numpy(dtype="datetime64[ns]"), g["team_id"].to_numpy())
                    for p, g in span.groupby("player", sort=False)}
        candidates: dict[int, set[int]] = {}
        for player, main in table["main"].items():
            candidates.setdefault(int(main), set()).add(int(player))
        for player, (_, teams) in timeline.items():
            for team in set(teams.tolist()):
                candidates.setdefault(int(team), set()).add(player)
        at_club = {(int(p), int(t)): float(m) for p, t, m in clubs[["player", "team_id", "minutes"]].itertuples(index=False)}
        for team, rows in season_sides.groupby("team_id"):
            team = int(team)
            got = fetched.get(team)
            players = sorted(candidates.get(team, ()))
            if got is None or pd.isna(got) or not players:
                continue  # no transfer list for the club (or nobody known): the squad is unknown
            days = np.sort(rows["date"].unique()).astype("datetime64[ns]")
            if window > 0:
                starts = days - np.timedelta64(window, "D")
            else:  # since the club's last match of last season (or last season's end)
                end = team_last.get((team, season - 1), season_last.get(season - 1))
                starts = days if end is None else np.full(len(days), np.datetime64(pd.Timestamp(end), "ns"))
            starts = np.minimum(starts, days)
            query = np.concatenate([days, starts])
            member = np.empty((len(players), len(query)), dtype=bool)
            for k, player in enumerate(players):
                home = int(table.at[player, "main"])
                if player in timeline:
                    dates, teams = timeline[player]
                    i = np.searchsorted(dates, query, side="right")
                    club = np.where(i > 0, teams[np.maximum(i - 1, 0)], home)
                else:
                    club = np.full(len(query), home)
                member[k] = club == team
            sub = table.loc[players]
            minutes, rating = sub["minutes"].to_numpy(float), sub["rating"].to_numpy(float)
            goals, top = sub["ga"].to_numpy(float), sub["top"].to_numpy(float)
            own = np.array([at_club.get((p, team), 0.0) for p in players])
            above = minutes * (rating - prior) / 90.0
            per_day: dict[np.datetime64, dict[str, float]] = {}
            for j, day in enumerate(days):
                now, before = member[:, j], member[:, len(days) + j]
                row = dict.fromkeys(names, np.nan)
                if pd.Timestamp(got) + max_age >= pd.Timestamp(day):
                    squad = np.flatnonzero(now)
                    best = squad[np.argsort(-minutes[squad], kind="mergesort")][:size]
                    total = minutes[best].sum()
                    if total > 0:
                        row["sq_rating"] = float((minutes[best] * rating[best]).sum() / total)
                        row["sq_ga90"] = float(goals[best].sum() / total * 90.0)
                        row["sq_top_tier"] = float(top[best].sum() / total)
                    row["sq_games"] = float(total / 90.0 / size)
                    joined, left = now & ~before, before & ~now
                    row["sqc_in_n"] = float((joined & (minutes >= min_minutes)).sum())
                    row["sqc_out_n"] = float((left & (minutes >= min_minutes)).sum())
                    row["sqc_net_games"] = float((minutes[joined].sum() - minutes[left].sum()) / 90.0)
                    row["sqc_net_quality"] = float(above[joined].sum() - above[left].sum())
                    row["sqc_kept_share"] = float(own[now].sum() / own.sum()) if own.sum() > 0 else np.nan
                per_day[day] = row
            for index, day in zip(rows.index, rows["date"].to_numpy(dtype="datetime64[ns]"), strict=True):
                for name, value in per_day[day].items():
                    values[name][index] = value
    return out.assign(**values)


def _xg_by_season(matches: pd.DataFrame, stats: pd.DataFrame | None) -> pd.DataFrame:
    """Per (team_id, season): average xG for and against over its matches with xG, and how many."""
    if stats is None or stats.empty or XG_KEY not in stats:
        return pd.DataFrame(columns=["team_id", "season", "xg", "xga", "n"])
    xg = stats.dropna(subset=[XG_KEY]).groupby(["match_id", "team_id"], as_index=False)[XG_KEY].mean()
    long = pd.concat([
        matches[["match_id", "season", "home_id", "away_id"]].set_axis(["match_id", "season", "team_id", "opp_id"], axis=1),
        matches[["match_id", "season", "away_id", "home_id"]].set_axis(["match_id", "season", "team_id", "opp_id"], axis=1),
    ], ignore_index=True)
    long = long.merge(xg, on=["match_id", "team_id"]).merge(
        xg.rename(columns={"team_id": "opp_id", XG_KEY: "against"}), on=["match_id", "opp_id"])
    return long.groupby(["team_id", "season"]).agg(xg=(XG_KEY, "mean"), xga=("against", "mean"),
                                                  n=(XG_KEY, "size")).reset_index()


def _team_quality(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """team_quality columns per (match, side), from the previous seasons' final tables and xG."""
    sides = _side_rows(matches)
    out = sides[["match_id", "side"]].copy()
    for name in TEAM_QUALITY_FEATURES:
        out[name] = np.nan
    league_last, *_ = _last_days(matches)
    standings = inputs.get("standings")
    if standings is not None and not standings.empty:
        table = standings.copy()
        table["size"] = table.groupby(["league", "season", "group"])["team_id"].transform("size")
        # final: API-Football updated the table on or after the league-season's last match (ours)
        last = table.apply(lambda r: league_last.get((str(r["league"]), int(r["season"]))), axis=1)
        updated = pd.to_datetime(table["updated"]).dt.normalize()
        table = table[last.notna() & updated.notna() & (updated >= pd.to_datetime(last))]
        table = table.sort_values("played", ascending=False, kind="mergesort").drop_duplicates(["team_id", "season"])
        played = table["played"].astype(float).where(table["played"] > 0)
        table = table.assign(
            ppg=table["points"] / played, gd_pg=table["goal_diff"] / played,
            rank_share=(table["rank"] - 1) / (table["size"] - 1).where(table["size"] > 1),
            home_ppg=table["home_points"] / table["home_played"].astype(float).where(table["home_played"] > 0),
            away_ppg=table["away_points"] / table["away_played"].astype(float).where(table["away_played"] > 0))
        by_team = table.set_index(["team_id", "season"])
        complete = set(zip(table["league"], table["season"], strict=True))
        countries: dict[Any, set[str]] = {}
        for lg in cfg("leagues"):
            countries.setdefault(lg.get("country"), set()).add(lg["code"])
        country_of = {lg["code"]: lg.get("country") for lg in cfg("leagues")}
        league_of = matches.set_index("match_id")["league"]
        for column, source in (("tq_ppg", "ppg"), ("tq_gd_pg", "gd_pg"), ("tq_rank_share", "rank_share")):
            key = pd.MultiIndex.from_arrays([sides["team_id"], sides["season"] - 1])
            out[column] = by_team[source].reindex(key).to_numpy(dtype=float)
        key = pd.MultiIndex.from_arrays([sides["team_id"], sides["season"] - 1])
        home_ppg, away_ppg = by_team["home_ppg"].reindex(key).to_numpy(float), by_team["away_ppg"].reindex(key).to_numpy(float)
        out["tq_venue_ppg"] = np.where(sides["side"] == "home", home_ppg, away_ppg)
        out["tq_ppg_prev2"] = by_team["ppg"].reindex(
            pd.MultiIndex.from_arrays([sides["team_id"], sides["season"] - 2])).to_numpy(dtype=float)
        prev_tier = by_team["tier"].reindex(key).to_numpy(dtype=float)
        change = np.full(len(sides), np.nan)
        for i, (match_id, season, tier, before) in enumerate(zip(sides["match_id"], sides["season"], sides["tier"],
                                                                  prev_tier, strict=True)):
            if not np.isnan(before):
                change[i] = before - float(tier)  # tier 2 -> 1 = +1 (promoted)
                continue
            country = country_of.get(league_of.get(match_id))
            tracked = countries.get(country, set())
            # every tracked division of the country has a final table last season and the club is in none: it came up
            # from a division we don't track
            if tracked and all((code, int(season) - 1) in complete for code in tracked) and float(tier) == max(
                    int(lg["tier"]) for lg in cfg("leagues") if lg["code"] in tracked):
                change[i] = 1.0
        out["tq_division_change"] = change
    xg = _xg_by_season(matches, inputs.get("af_team_stats"))
    if not xg.empty:
        xg = xg[xg["n"] >= cfg("features.team_quality.xg_min_matches")].set_index(["team_id", "season"])
        key = pd.MultiIndex.from_arrays([sides["team_id"], sides["season"] - 1])
        out["tq_xg_pg"] = xg["xg"].reindex(key).to_numpy(dtype=float)
        out["tq_xga_pg"] = xg["xga"].reindex(key).to_numpy(dtype=float)
    return out


def prekickoff_features(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """match_id, side + PREKICKOFF_SIDE_FEATURES (NaN where the data doesn't reach)."""
    needed = {"match_id", "date", "season", "tier", "league", "status", "home_id", "away_id"}
    if not needed <= set(matches.columns):
        sides = pd.concat([matches[["match_id"]].assign(side="home"), matches[["match_id"]].assign(side="away")],
                          ignore_index=True)
        return sides.assign(**dict.fromkeys(PREKICKOFF_SIDE_FEATURES, np.nan))
    matches = matches.assign(date=pd.to_datetime(matches["date"]))
    squad = _squad_features(matches, inputs)
    quality = _team_quality(matches, inputs)
    return squad.merge(quality, on=["match_id", "side"], how="left")
