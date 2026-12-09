"""API-Football data put to use (2026-12-05): match-stats and xG form, missing key players, the announced
lineup, held-out selection per market, split-club merging and the coverage page's numbers."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models.extra_inputs import (
    AF_ABSENCE_FEATURES,
    AF_LINEUP_FEATURES,
    AF_STATS_FEATURES,
    AF_XG_FEATURES,
    XG_KEY,
    extra_features,
    injury_covered,
)

STAT_KEYS = list(cfg("features.af_stats.stats").values())


def _matches(n: int = 4, gap_days: int = 7, start: str = "2025-01-04") -> pd.DataFrame:
    """Team 10 at home to 20, 30, 20, 30... (one match a week), all finished 2-1."""
    days = pd.date_range(start, periods=n, freq=f"{gap_days}D")
    return pd.DataFrame({"match_id": range(1, n + 1), "date": days, "home_id": 10,
                         "away_id": [20 if i % 2 == 0 else 30 for i in range(n)], "home_goals": 2, "away_goals": 1,
                         "league": "ENG1", "season": 2024})


def _stats(matches: pd.DataFrame, xg_home: list[float]) -> pd.DataFrame:
    rows = []
    for (match_id, home, away), xg in zip(matches[["match_id", "home_id", "away_id"]].itertuples(index=False), xg_home,
                                           strict=True):
        rows.append({"match_id": match_id, "team_id": home, **dict.fromkeys(STAT_KEYS, 10.0), XG_KEY: xg})
        rows.append({"match_id": match_id, "team_id": away, **dict.fromkeys(STAT_KEYS, 4.0), XG_KEY: 0.5})
    return pd.DataFrame(rows)


def test_af_groups_are_registered_and_settings_driven() -> None:
    from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS

    for group, names in (("af_stats", AF_STATS_FEATURES), ("af_xg", AF_XG_FEATURES),
                         ("af_absences", AF_ABSENCE_FEATURES), ("af_lineup", AF_LINEUP_FEATURES)):
        assert group in cfg("training.feature_groups")
        assert set(FEATURE_GROUPS[group]) == {f"{side}_{n}" for side in ("home", "away") for n in names}
        assert set(FEATURE_GROUPS[group]) <= set(FEATURE_COLUMNS)
    assert cfg("training.feature_groups.af_lineup.report_only") is True


def test_xg_and_stats_form_only_use_earlier_matches() -> None:
    matches = _matches()
    stats = _stats(matches, [1.0, 2.0, 3.0, 4.0])
    out = extra_features(matches, {"af_team_stats": stats}).set_index("match_id")
    assert np.isnan(out.loc[1, "home_afx_xg_for"])  # nothing before the first match
    assert out.loc[2, "home_afx_xg_for"] == pytest.approx(1.0)  # only match 1
    halflife = cfg("features.af_xg.halflife_matches")
    expected = pd.Series([1.0, 2.0]).ewm(halflife=halflife).mean().iloc[-1]
    assert out.loc[3, "home_afx_xg_for"] == pytest.approx(expected)
    assert out.loc[2, "home_afx_xg_against"] == pytest.approx(0.5)
    assert out.loc[2, "home_afx_finish"] == pytest.approx(2 - 1.0)  # goals minus xG
    assert out.loc[2, "home_afx_keep"] == pytest.approx(1 - 0.5)
    assert out.loc[2, "home_afs_box_shots_for"] == pytest.approx(10.0)
    assert out.loc[2, "home_afs_box_shots_against"] == pytest.approx(4.0)
    # Changing a later match never changes an earlier match's inputs.
    later = stats.copy()
    later.loc[(later["match_id"] == 4) & (later["team_id"] == 10), XG_KEY] = 99.0
    again = extra_features(matches, {"af_team_stats": later}).set_index("match_id")
    pd.testing.assert_series_equal(out["home_afx_xg_for"], again["home_afx_xg_for"])


def test_form_without_xg_or_stale_is_unknown() -> None:
    matches = _matches(n=3, gap_days=cfg("features.af_xg.max_age_days") + 1)
    stats = _stats(matches, [1.0, np.nan, 3.0])
    out = extra_features(matches, {"af_team_stats": stats}).set_index("match_id")
    assert out[[f"home_{f}" for f in AF_XG_FEATURES]].isna().all().all()  # last xG match too long ago
    assert out.loc[[2, 3], [f"home_{f}" for f in AF_STATS_FEATURES]].isna().all().all()
    no_data = extra_features(matches, {}).set_index("match_id")
    assert no_data[[f"home_{f}" for f in (*AF_XG_FEATURES, *AF_STATS_FEATURES)]].isna().all().all()


def _players(n_matches: int, extra: list[tuple] | None = None) -> pd.DataFrame:
    """Team 10: players 1..11 start every match (player 1 rated 9, the rest 6); player 12 on the bench."""
    rows = []
    for m in range(1, n_matches + 1):
        day = pd.Timestamp("2025-01-04") + pd.Timedelta(days=7 * (m - 1))
        for p in range(1, 13):
            rows.append({"date": day, "fixture": 900 + m, "match_id": m, "player": p, "team_id": 10,
                         "minutes": 90 if p <= 11 else 10, "rating": 9.0 if p == 1 else 6.0, "started": p <= 11})
    for row in extra or []:
        rows.append(dict(zip(["date", "fixture", "match_id", "player", "team_id", "minutes", "rating", "started"],
                             row, strict=True)))
    return pd.DataFrame(rows)


def test_missing_key_player_counts_with_quality_and_unknown_without_lists(settings_override) -> None:
    settings_override({"features": {"injury_cover_days": 7}})
    matches = _matches(n=4)
    players = _players(3)
    # The star is out for match 4; a bench player is listed for match 3, so the lists are running from match 3 on.
    missing = pd.DataFrame({"match_id": [3, 4], "team_id": [10, 10], "player": [12, 1]})
    doubtful = pd.DataFrame({"match_id": [4], "team_id": [10], "player": [5]})
    out = extra_features(matches, {"af_players": players, "af_missing": missing, "af_doubtful": doubtful})
    out = out.set_index("match_id")
    assert out.loc[4, "home_afa_missing_n"] == 1 and out.loc[4, "home_afa_doubtful_n"] == 1
    assert out.loc[4, "home_afa_missing_quality"] > 0 and out.loc[4, "home_afa_best_missing"] > 0
    assert out.loc[3, "home_afa_missing_n"] == 0 and out.loc[3, "home_afa_best_missing"] == 0  # covered, none out
    # A league season without injury lists: unknown, not "nobody missing".
    other = matches.assign(season=2023)
    blank = extra_features(other, {"af_players": players, "af_missing": missing.iloc[:0]}).set_index("match_id")
    assert blank[[f"home_{f}" for f in AF_ABSENCE_FEATURES]].isna().all().all()
    # Only lists up to the match day count (code review M12): before the first list it is unknown...
    assert injury_covered(matches, missing) == {3, 4}
    # ...and so it is once lists stop for longer than features.injury_cover_days (e.g. the free plan).
    assert injury_covered(matches, missing.iloc[:1].assign(match_id=1)) == {1, 2}


def test_announced_lineup_compares_with_the_usual_xi() -> None:
    matches = _matches(n=4)
    day4 = pd.Timestamp("2025-01-25")
    # Match 4: the star (player 1) is benched and player 12 starts.
    rotated = [(day4, 904, 4, p, 10, 90 if p != 1 else 0, 6.0, p != 1) for p in range(1, 13)]
    players = _players(3, rotated)
    out = extra_features(matches, {"af_players": players}).set_index("match_id")
    assert out.loc[4, "home_afl_regulars_benched"] == 1
    assert out.loc[4, "home_afl_xi_vs_usual"] < 0
    assert out.loc[3, "home_afl_regulars_benched"] == 0
    assert out.loc[3, "home_afl_xi_vs_usual"] == pytest.approx(0)
    # The lineup's own ratings in that match are never used (strictly earlier ratings only).
    assert out.loc[2, "home_afl_xi_rating"] == pytest.approx(out.loc[2, "home_afp_squad_rating"])
    # No lineup announced (an upcoming match): unknown.
    upcoming = pd.concat([matches, matches.iloc[[-1]].assign(match_id=5, date=day4 + pd.Timedelta(days=7))])
    assert extra_features(upcoming, {"af_players": players}).set_index("match_id").loc[
        5, [f"home_{f}" for f in AF_LINEUP_FEATURES]].isna().all()


def test_selection_scores_each_market_and_never_keeps_report_only(monkeypatch, settings_override) -> None:
    from backend.models import ml
    from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS
    from backend.training import select_feature_groups

    settings_override({"training": {"auto_select_seasons": 1, "warmup_days": 0, "auto_select_min_coverage": 0.1}})
    n = 40
    rng = np.random.default_rng(0)
    feats = pd.DataFrame(np.nan, index=range(n), columns=list(FEATURE_COLUMNS))
    feats = feats.assign(match_id=range(n), date=pd.date_range("2024-08-01", periods=n), season=[2023] * 20 + [2024] * 20,
                         league="ENG1", status="finished", y_1x2=rng.integers(0, 3, n).astype(float),
                         y_over25=rng.integers(0, 2, n).astype(float), y_btts=rng.integers(0, 2, n).astype(float))
    for group in ("af_xg", "af_lineup"):
        feats[list(FEATURE_GROUPS[group])] = 1.0

    def fake_walk_forward(data, family, first, report, per_league=True):
        good = data[list(FEATURE_GROUPS["af_xg"]) + list(FEATURE_GROUPS["af_lineup"])].notna().any(axis=1)
        test = data[data["season"] >= first]
        sharp = good.loc[test.index].to_numpy()[:, None]
        onehot = np.eye(3)[test["y_1x2"].astype(int)]
        p = np.where(sharp, 0.6 * onehot + 0.4 / 3, 1 / 3)
        q_over = np.where(sharp[:, 0], 0.4 * test["y_over25"] + 0.3, 0.5)
        q_btts = np.where(sharp[:, 0], 0.4 * test["y_btts"] + 0.3, 0.5)
        preds = pd.DataFrame({"match_id": test["match_id"].to_numpy(), "p_home": p[:, 0], "p_draw": p[:, 1],
                              "p_away": p[:, 2], "p_over25": q_over, "p_btts": q_btts})
        return {"global": preds}, None

    monkeypatch.setattr(ml, "walk_forward", fake_walk_forward)

    class Report:
        def stage(self, *a): pass
        def finish_model(self): pass

    chosen, tested = select_feature_groups(feats, Report(), set())
    assert chosen["af_xg"] is True
    assert chosen["af_lineup"] is False and tested["groups"]["af_lineup"]["report_only"] is True
    assert "only tested" in tested["groups"]["af_lineup"]["why"]
    assert set(tested["groups"]["af_xg"]["markets"]) == {"1x2", "ou25", "btts"}
    assert all(m["gain"] > 0 for m in tested["groups"]["af_xg"]["markets"].values())
    assert tested["groups"]["coach"]["why"] == "too little data"


@pytest.mark.db
async def test_split_club_is_found_and_merged(db_session) -> None:
    from sqlalchemy import select

    from backend.database.models import Competition, Match, ProviderEntityMapping, Season, Team
    from backend.identity.team_merge import find_split_teams, merge_split_teams

    comp = Competition(code="TSP2", name="Test Segunda", country="Testland", tier=2)
    db_session.add(comp)
    await db_session.flush()
    old, new = Season(competition_id=comp.id, start_year=2017, label="2017/18"), \
        Season(competition_id=comp.id, start_year=2025, label="2025/26")
    teams = [Team(name=n, country="Testland") for n in ("Leonesa", "Cultural Leonesa", "Lorca")]
    db_session.add_all([old, new, *teams])
    await db_session.flush()
    split, real, lorca = teams
    for af_id, team in (("725", real), ("80", lorca)):
        db_session.add(ProviderEntityMapping(provider_name="api_football", entity_type="team",
                                             provider_entity_id=af_id, provider_label=team.name, status="active",
                                             canonical_id=team.id))
    start = date(2017, 8, 18)
    n = cfg("identity.split_min_matches")
    for i in range(n):  # 2017/18: our feed called the club "Leonesa"; API-Football knows it as club 725
        day = start + timedelta(days=7 * i)
        home, away = (lorca, split) if i % 2 == 0 else (split, lorca)
        db_session.add(Match(competition_id=comp.id, season_id=old.id, match_date=day, home_team_id=home.id,
                             away_team_id=away.id, status="finished", home_goals=i, away_goals=1))
        db_session.add(ProviderEntityMapping(
            provider_name="api_football", entity_type="match", provider_entity_id=str(5000 + i), provider_label="x",
            status="unresolved", context={"date": day.isoformat(), "home_id": "80" if home is lorca else "725",
                                          "away_id": "725" if home is lorca else "80", "home_goals": i,
                                          "away_goals": 1}))
    db_session.add(Match(competition_id=comp.id, season_id=new.id, match_date=date(2025, 9, 1), home_team_id=real.id,
                         away_team_id=lorca.id, status="finished", home_goals=1, away_goals=0))
    await db_session.flush()

    assert await find_split_teams(db_session) == [{"drop_id": split.id, "keep_id": real.id, "votes": n}]
    result = await merge_split_teams(db_session)
    assert result["linked"] == n
    assert (await db_session.execute(select(Team.id).where(Team.id == split.id))).first() is None
    owners = (await db_session.execute(select(Match.home_team_id, Match.away_team_id))).all()
    assert all(split.id not in pair for pair in owners)
    assert await find_split_teams(db_session) == []


@pytest.mark.db
async def test_two_clubs_in_one_season_are_never_merged(db_session, settings_override) -> None:
    from backend.database.models import Competition, Match, ProviderEntityMapping, Season, Team
    from backend.identity.team_merge import find_split_teams

    settings_override({"identity": {"split_min_matches": 1}})
    comp = Competition(code="TSP3", name="Test", country="Testland", tier=2)
    db_session.add(comp)
    await db_session.flush()
    season = Season(competition_id=comp.id, start_year=2020, label="2020/21")
    a, b, c = (Team(name=n, country="Testland") for n in ("A", "B", "C"))
    db_session.add_all([season, a, b, c])
    await db_session.flush()
    for af_id, team in (("1", b), ("2", c)):
        db_session.add(ProviderEntityMapping(provider_name="api_football", entity_type="team", provider_entity_id=af_id,
                                             provider_label=team.name, status="active", canonical_id=team.id))
    db_session.add_all([
        Match(competition_id=comp.id, season_id=season.id, match_date=date(2020, 9, 1), home_team_id=a.id,
              away_team_id=c.id, status="finished", home_goals=1, away_goals=0),
        Match(competition_id=comp.id, season_id=season.id, match_date=date(2020, 9, 8), home_team_id=b.id,
              away_team_id=c.id, status="finished", home_goals=2, away_goals=0),
        ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="77",
                              provider_label="x", status="unresolved",
                              context={"date": "2020-09-01", "home_id": "1", "away_id": "2", "home_goals": 1,
                                       "away_goals": 0})])
    await db_session.flush()
    assert await find_split_teams(db_session) == []  # A and B played in the same season: two clubs


@pytest.mark.db
async def test_coverage_report_counts_per_league_and_season(db_session) -> None:
    from backend.collector.af_coverage import coverage_report, season_label
    from backend.database.models import RawProviderObservation

    league = cfg("leagues")[0]
    finished = cfg("collector.providers.api_football.statuses_finished")[0]
    params = {"league": league["api_football"], "season": 2024}
    fixtures = {"response": [
        {"fixture": {"id": 1, "status": {"short": finished}}, "teams": {"home": {"id": 5}, "away": {"id": 6}}},
        {"fixture": {"id": 2, "status": {"short": "NS"}}, "teams": {"home": {"id": 6}, "away": {"id": 5}}}]}
    injuries = {"response": [{"fixture": {"id": 2}}, {"fixture": {"id": 2}}]}
    now = datetime.now(UTC)
    for endpoint, payload in (("fixtures", fixtures), ("injuries", injuries)):
        db_session.add(RawProviderObservation(
            provider_name="api_football", endpoint=endpoint, request_id=str(uuid4()), requested_at=now,
            received_at=now, request_parameters=params, response_headers={}, payload_format="json",
            payload_hash=endpoint, payload=payload, status="stored", http_status=200))
    await db_session.flush()
    report = await coverage_report(db_session)
    row = next(r for r in report["seasons"] if r["league"] == league["code"] and r["season"] == 2024)
    assert row["label"] == season_label(2024) == "2024/25"
    assert (row["fixtures"], row["finished"], row["mapped"], row["xg"]) == (2, 1, 0, 0)
    assert (row["injury_entries"], row["injury_fixtures"]) == (2, 1)
    assert row["clubs"]["clubs"] == 2 and row["clubs"]["coaches"] == 0
    assert report["issues"]["matches_mapped_twice"] == 0


async def test_coverage_route_is_served(monkeypatch) -> None:
    from httpx import ASGITransport, AsyncClient

    from backend.api.main import app
    from backend.collector import af_coverage

    async def fake(session, fresh=False):
        return {"seasons": [], "fresh": fresh}

    monkeypatch.setattr(af_coverage, "cached_coverage", fake)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        answer = await client.get("/api/collector/api-football/coverage?fresh=true")
    assert answer.json() == {"seasons": [], "fresh": True}
