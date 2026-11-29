"""Player stats per club and season, and the current-club logic (lineups + squad lists)."""

from datetime import UTC, datetime

import pandas as pd

from backend.collector.squads import match_club
from backend.models.player_stats import (
    APPEARANCE_COLUMNS,
    SquadList,
    appearance_minutes,
    current_clubs,
    match_squad,
    person_key,
    same_person,
    stints,
)

OLD, NEW = 2025, 2026


def app(player, team, day, season, started=True, on=None, off=None, goals=0, assists=0, league="ENG1"):
    return (player, team, pd.Timestamp(day), season, f"{season}/{(season + 1) % 100:02d}", league, started, on, off,
            goals, assists)


def frame(rows):
    return pd.DataFrame(rows, columns=list(APPEARANCE_COLUMNS))


def test_minutes_count_a_full_match_as_90_and_skip_unused_subs() -> None:
    f = frame([app(1, 10, "2026-09-01", NEW, off=96),            # full match, ended in stoppage time
               app(1, 10, "2026-09-08", NEW, off=60),            # subbed off on 60
               app(2, 10, "2026-09-01", NEW, started=False, on=70),  # on at 70
               app(3, 10, "2026-09-01", NEW, started=False)])    # unused substitute
    minutes = appearance_minutes(f).tolist()
    assert minutes[:3] == [90.0, 60.0, 20.0]
    assert pd.isna(minutes[3])


def test_stats_are_per_club_and_season_not_lifetime() -> None:
    """The reported bug: a player's whole career was credited to his latest club."""
    rows = [app(7, 1, f"2025-0{m}-01", OLD, goals=1) for m in range(1, 6)]           # 5 matches for club 1 last season
    rows += [app(7, 2, "2026-09-01", NEW, off=45, assists=1), app(7, 2, "2026-09-08", NEW, started=False)]
    out = stints(frame(rows)).set_index(["team_id", "season_start"])
    assert out.loc[(1, OLD), ["apps", "minutes", "goals"]].tolist() == [5, 450, 5]
    new = out.loc[(2, NEW)]
    assert (new["apps"], new["starts"], new["minutes"], new["assists"]) == (1, 1, 45, 1)  # the unused sub adds nothing


def test_current_club_is_the_latest_appearance() -> None:
    rows = [app(7, 1, "2025-05-01", OLD), app(7, 2, "2026-09-01", NEW), app(8, 2, "2026-09-01", NEW)]
    out = current_clubs(frame(rows), {7: "A Player", 8: "B Player"}, {1: NEW, 2: NEW}, []).set_index("player_id")
    assert out.loc[7, "current_team_id"] == 2 and out.loc[7, "current"]
    assert out.loc[7, "club_source"] == "lineups"


def test_a_newer_squad_list_moves_a_player_who_has_not_played_for_his_new_club_yet() -> None:
    rows = [app(7, 1, "2026-05-01", OLD), app(9, 2, "2026-09-01", NEW), app(9, 1, "2026-09-01", NEW)]
    squads = [SquadList(team_id=2, season_start=NEW, received_at=datetime(2026, 9, 20, tzinfo=UTC),
                        names=["Emiliano Martínez", "Someone Else"])]
    out = current_clubs(frame(rows), {7: "Emiliano Martinez", 9: "Someone Else"}, {1: NEW, 2: NEW}, squads)
    row = out.set_index("player_id").loc[7]
    assert (row["current_team_id"], row["current"], row["club_source"]) == (2, True, "squad list")


def test_a_lineup_newer_than_the_squad_list_wins() -> None:
    rows = [app(7, 1, "2026-10-01", NEW)]
    squads = [SquadList(team_id=2, season_start=NEW, received_at=datetime(2026, 9, 1, tzinfo=UTC), names=["Joe Bloggs"])]
    row = current_clubs(frame(rows), {7: "Joe Bloggs"}, {1: NEW, 2: NEW}, squads).set_index("player_id").loc[7]
    assert row["current_team_id"] == 1 and row["club_source"] == "lineups"


def test_left_the_club_when_its_squad_list_omits_him_and_he_has_not_played_this_season() -> None:
    rows = [app(7, 1, "2026-05-01", OLD), app(8, 1, "2026-09-01", NEW)]
    squads = [SquadList(team_id=1, season_start=NEW, received_at=datetime(2026, 9, 2, tzinfo=UTC), names=["Still Here"])]
    out = current_clubs(frame(rows), {7: "Gone Player", 8: "Still Here"}, {1: NEW}, squads).set_index("player_id")
    assert not out.loc[7, "current"]   # summer departure: not listed, no minutes this season
    assert out.loc[8, "current"] and out.loc[8, "club_source"] == "lineups + squad list"


def test_without_a_squad_list_last_seasons_players_count_until_current_days(monkeypatch) -> None:
    rows = [app(7, 1, "2026-05-01", OLD), app(8, 1, "2026-09-01", NEW)]
    out = current_clubs(frame(rows), {7: "A", 8: "B"}, {1: NEW}, []).set_index("player_id")
    assert out.loc[7, "current"]  # 4 months before the club's latest match, within players.current_days
    monkeypatch.setattr("backend.models.player_stats.cfg",
                        lambda key: 30 if key == "players.current_days" else 365)
    out = current_clubs(frame(rows), {7: "A", 8: "B"}, {1: NEW}, []).set_index("player_id")
    assert not out.loc[7, "current"]


def test_name_matching() -> None:
    assert person_key("Rúben Dias") == ("ruben", "dias")
    assert same_person(person_key("Emi Martínez"), person_key("Emiliano Martinez"))
    assert not same_person(person_key("Lisandro Martínez"), person_key("Emiliano Martínez"))
    found = match_squad({1: "Emiliano Martínez", 2: "Lisandro Martínez", 3: "Danilo"}, ["Emiliano Martinez", "Danilo"])
    assert found == {1: "Emiliano Martinez", 3: "Danilo"}
    assert match_squad({1: "John Smith", 2: "Jack Smith"}, ["J Smith"]) == {}  # fits two players: skipped


def test_club_names_from_football_data_org_match_ours_within_the_league() -> None:
    aliases = {"manchester united": 1, "man united": 1, "manchester city": 2, "real sociedad": 3, "real madrid": 4,
               "deportivo la coruna": 5, "la coruna": 5}
    assert match_club(["Manchester United FC", "Man United"], aliases, {1, 2}) == 1
    assert match_club(["Real Sociedad de Fútbol", "Real Sociedad"], aliases, {3, 4}) == 3
    assert match_club(["RC Deportivo La Coruña", "Deportivo"], aliases, {3, 4, 5}) == 5
    assert match_club(["Manchester United FC"], aliases, {2}) is None  # not a club of this league
