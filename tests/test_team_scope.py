"""Team scope filter (top divisions / + second tiers / every club) and the player-to-club map."""

import pandas as pd

from backend.api.routes_players import TABLE_COLUMNS, player_team_rows
from backend.core.settings import cfg
from backend.team_scope import Division, divisions_from_rows, in_scope, league_in_scope, scope_tiers


def test_a_club_plays_in_the_league_of_its_latest_season() -> None:
    rows = [
        (1, 2025, "ENG2", 46), (1, 2026, "ENG1", 13),   # promoted: Premier League club now
        (2, 2025, "ENG1", 38), (2, 2026, "ENG2", 14),   # relegated: Championship club now
        (3, 2018, "ESP2", 42),                          # folded / dropped out: no current division
    ]
    d = divisions_from_rows(rows)
    assert (d[1].league, d[1].tier, d[1].current) == ("ENG1", 1, True)
    assert (d[2].league, d[2].tier, d[2].current) == ("ENG2", 2, True)
    assert d[3].current is False


def test_scopes() -> None:
    top = Division("ENG1", 1, 2026, True)
    second = Division("ENG2", 2, 2026, True)
    former = Division("ESP2", 2, 2018, False)
    assert cfg("teams.default_scope") == "top"
    assert in_scope(top, "top") and not in_scope(second, "top") and not in_scope(former, "top")
    assert in_scope(second, "tracked") and not in_scope(former, "tracked")
    assert in_scope(former, "all") and in_scope(None, "all") and scope_tiers("all") is None
    assert not in_scope(None, "top")
    assert league_in_scope("ITA1", "top") and not league_in_scope("ITA2", "top") and league_in_scope("ITA2", "tracked")
    assert in_scope(top, "no-such-scope")  # unknown scope -> the default


def test_player_to_club_map_takes_the_current_club_and_latest_season_there() -> None:
    def row(pid, team, season_start, season, apps, current, current_team):
        return {"id": pid, "name": f"P{pid}", "team_id": team, "league": "ENG1", "season_start": season_start,
                "season": season, "apps": apps, "starts": apps, "minutes": apps * 90, "goals": 0, "assists": 0,
                "last_played": f"{season_start + 1}-01-01", "impact": 0.1, "current_team_id": current_team,
                "current": current, "club_source": "lineups + squad list"}
    table = pd.DataFrame([row(7, 1, 2025, "2025/26", 30, False, 2), row(7, 2, 2026, "2026/27", 8, True, 2),
                          row(8, 3, 2024, "2024/25", 20, False, 3)]).reindex(columns=list(TABLE_COLUMNS))
    divisions = {2: Division("ENG1", 1, 2026, True), 3: Division("ESP2", 2, 2018, False)}
    out = {r["player_id"]: r for r in player_team_rows(table, divisions)}
    assert (out[7]["team_id"], out[7]["season"], out[7]["apps"], out[7]["current"], out[7]["league"]) == \
        (2, "2026/27", 8, True, "ENG1")
    assert out[8]["current"] is False and out[8]["league"] is None  # his club has no current division
