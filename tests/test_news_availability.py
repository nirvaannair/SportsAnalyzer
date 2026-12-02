"""News used in the match analysis: players named in the news and their availability, a mood that no
single source can dominate, availability features for the models, and the match news brief."""

from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.match_news import absence, cutoff_for, summary, verdict
from backend.models.ml import known_features
from backend.models.players import NEWS_PLAYER_FEATURES, player_features
from backend.scraping.news_loader import news_sources
from backend.scraping.news_mood import balanced_mood
from backend.scraping.news_players import players_in_text

ARSENAL = {1: "Bukayo Saka", 2: "Martin Ødegaard", 3: "Declan Rice", 4: "Ben White", 5: "Kai Havertz"}


def status_of(found, player_id):
    return {f.player_id: f.status for f in found}.get(player_id, "missing")


# --- finding players and their status -------------------------------------------------------------

def test_statuses_in_english() -> None:
    found = players_in_text("Saka ruled out for six weeks; Havertz back in training", "Rice faces late fitness test",
                            {10: ARSENAL})
    assert status_of(found, 1) == "out" and status_of(found, 5) == "back" and status_of(found, 3) == "doubt"


def test_a_longer_phrase_wins_and_lists_share_a_status() -> None:
    assert status_of(players_in_text("Odegaard could miss the derby", None, {10: ARSENAL}), 2) == "doubt"
    found = players_in_text("Saka, Odegaard and Rice ruled out of the derby", None, {10: ARSENAL})
    assert {status_of(found, p) for p in (1, 2, 3)} == {"out"}


def test_names_need_capitals_and_a_unique_surname() -> None:
    assert status_of(players_in_text("Arsenal fans eat rice", None, {10: ARSENAL}), 3) == "missing"
    two_whites = {10: {**ARSENAL, 6: "Joe White"}}
    found = players_in_text("White injured in training", None, two_whites)
    assert status_of(found, 4) == "missing" and status_of(found, 6) == "missing"  # which White? skip
    assert status_of(players_in_text("Ben White injured in training", None, two_whites), 4) == "out"


def test_a_phrase_before_the_name_does_not_cross_a_comma() -> None:
    squad = {1: {10: "Brice Samba", 11: "Kilian Belazzoug"}}
    text = ("En l'absence de Brice Samba, blessé à la hanche et indisponible pendant plusieurs semaines, "
            "Kilian Belazzoug vient de prolonger son contrat")
    found = players_in_text("Rennes prolonge Kilian Belazzoug", text, squad, "fr")
    assert status_of(found, 10) == "out" and status_of(found, 11) is None


def test_ignore_phrases_and_other_languages() -> None:
    assert status_of(players_in_text("Genoa, Marcandalli: amareggiati per il ko con l'Inter", None,
                                     {1: {7: "Alessandro Marcandalli"}}, "it"), 7) is None
    found = players_in_text("Juve", "Kelly ko, Nico Gonzalez e Milik nuovamente a disposizione",
                            {1: {20: "Lloyd Kelly", 21: "Nico González", 22: "Arkadiusz Milik"}}, "it")
    assert (status_of(found, 20), status_of(found, 21), status_of(found, 22)) == ("out", "back", "back")
    assert status_of(players_in_text("Musiala fällt monatelang aus", None, {1: {5: "Jamal Musiala"}}, "de"), 5) == "out"
    assert status_of(players_in_text("Pedri, baja por lesión", None, {1: {5: "Pedri"}}, "es"), 5) == "out"
    assert status_of(players_in_text("Winner in injury time from Saka", None, {10: ARSENAL}), 1) is None
    assert status_of(players_in_text("Fan handed suspended prison sentence for abuse of Saka", None,
                                     {10: ARSENAL}), 1) is None


# --- sources and a balanced mood ----------------------------------------------------------------------

def test_many_kinds_of_source() -> None:
    sources = news_sources()
    kinds = {s["kind"] for s in sources}
    assert kinds == set(cfg("news.source_kinds"))  # outlets, local papers, fan sites, blogs, fantasy
    fans = [s for s in sources if s["kind"] == "fan"]
    assert len(fans) >= 15 and all(s["team"] for s in fans)  # every fan site is tied to its club
    assert sum(1 for s in sources if s["name"] == "espn") == 1 and len(sources) >= 70


def test_one_source_cannot_outvote_the_rest() -> None:
    cap = cfg("news.balance.max_articles_per_source")
    many_bad = [("espn", 1.0, -1.0, 0.0)] * (cap * 4)
    one_good = [("bbc", 1.0, 1.0, 0.0)] * cap
    mood = balanced_mood(many_bad + one_good)
    assert mood["sentiment"] == pytest.approx(0.0)  # capped to `cap` articles each: they cancel out
    assert mood["volume"] == cap * 5 and mood["sources"] == 2
    assert balanced_mood([])["sentiment"] is None


def test_fan_sites_count_less_for_mood() -> None:
    fan = next(s["name"] for s in news_sources() if s["kind"] == "fan")
    mood = balanced_mood([(fan, 1.0, 1.0, 0.0), ("bbc", 1.0, -1.0, 0.0)])
    assert mood["sentiment"] < 0  # the neutral outlet outweighs the fan site


# --- model features ---------------------------------------------------------------------------------

def _season(n_rounds: int = 12):
    """Team 1 v team 2 weekly; player 100 is team 1's regular. The last match is upcoming."""
    matches, lineups = [], []
    day = pd.Timestamp("2026-08-01")
    for i in range(n_rounds):
        upcoming = i == n_rounds - 1
        matches.append({"match_id": i + 1, "date": day, "home_id": 1, "away_id": 2,
                        "status": "scheduled" if upcoming else "finished",
                        "home_goals": None if upcoming else 1, "away_goals": None if upcoming else 0})
        if not upcoming:
            for pid in range(100, 112):  # 12 players: 100-110 start, 111 never does
                lineups.append((i + 1, day, 1, pid, pid != 111, None if pid != 111 else 80, None))
            for pid in range(200, 211):
                lineups.append((i + 1, day, 2, pid, True, None, None))
        day += pd.Timedelta(days=7)
    cols = ["match_id", "date", "team_id", "player_id", "started", "minute_on", "minute_off"]
    goals = pd.DataFrame(columns=["match_id", "team_id", "minute", "kind"])
    return pd.DataFrame(matches), pd.DataFrame(lineups, columns=cols), goals


def test_news_absences_become_features_point_in_time() -> None:
    matches, lineups, goals = _season()
    last = matches.iloc[-1]
    reports = pd.DataFrame({"player_id": [100, 101, 102], "status": ["out", "doubt", "out"],
                            "published_at": [last["date"] - pd.Timedelta(days=2), last["date"] - pd.Timedelta(days=1),
                                             last["date"] + pd.Timedelta(hours=3)]})  # same day: too late
    since = matches.iloc[-3]["date"]
    feats = player_features(matches, lineups, goals, news_players=reports, news_since=since).set_index("match_id")
    row = feats.loc[last["match_id"]]
    assert row["home_news_out_n"] == pytest.approx(1 + cfg("news.availability.doubt_weight"))
    assert row["away_news_out_n"] == 0
    assert np.isnan(feats.loc[1, "home_news_out_n"])  # before news collection started
    without = player_features(matches, lineups, goals).set_index("match_id")
    # The reported-out regular leaves the expected XI: one regular missing, and the XI changes.
    assert row["home_regulars_out"] == 1 and without.loc[last["match_id"], "home_regulars_out"] == 0
    assert set(NEWS_PLAYER_FEATURES) <= {c.replace("home_", "") for c in feats.columns}


def test_a_later_return_cancels_an_absence() -> None:
    matches, lineups, goals = _season()
    last = matches.iloc[-1]
    reports = pd.DataFrame({"player_id": [100, 100], "status": ["out", "back"],
                            "published_at": [last["date"] - pd.Timedelta(days=4), last["date"] - pd.Timedelta(days=1)]})
    feats = player_features(matches, lineups, goals, news_players=reports,
                            news_since=matches.iloc[0]["date"]).set_index("match_id")
    assert feats.loc[last["match_id"], "home_news_out_n"] == 0


def test_saved_models_keep_working_when_features_are_added() -> None:
    from backend.models.features import FEATURE_COLUMNS

    older = [c for c in FEATURE_COLUMNS if "news_out" not in c]
    assert known_features(older, "model") == older  # a model trained before the news features still loads
    with pytest.raises(ValueError):
        known_features([*older, "home_feature_that_was_removed"], "model")


# --- the match news brief ---------------------------------------------------------------------------

def test_news_stops_at_kickoff() -> None:
    now = datetime(2026, 12, 2, 12, tzinfo=UTC)
    assert cutoff_for(date(2026, 11, 1), datetime(2026, 11, 1, 15, tzinfo=UTC), now) == datetime(2026, 11, 1, 15, tzinfo=UTC)
    assert cutoff_for(date(2026, 12, 9), None, now) == now  # upcoming: everything up to now


def test_absence_verdict_and_summary() -> None:
    reported = [{"name": "Saka", "status": "out", "impact": 0.4}, {"name": "Rice", "status": "doubt", "impact": 0.2},
                {"name": "White", "status": "back", "impact": 0.3}]
    n, impact = absence(reported)
    assert n == pytest.approx(1 + cfg("news.availability.doubt_weight"))
    assert impact == pytest.approx(0.4 + cfg("news.availability.doubt_weight") * 0.2)
    home = {"reported": reported, "out_impact": impact, "mood": -0.3, "mood_label": "bad", "articles": 9,
            "sources": 5, "manager_stories": 1}
    away = {"reported": [], "out_impact": 0.0, "mood": 0.2, "mood_label": "good", "articles": 4, "sources": 3,
            "manager_stories": 0}
    v = verdict(home, away, ("Arsenal", "Chelsea"))
    assert v["favours"] == "away" and len(v["reasons"]) == 2
    text = summary("Arsenal", home)
    assert "1 reported out (Saka)" in text and "1 doubtful (Rice)" in text and "White back" in text
    assert "9 articles across 5 sources" in text


def test_losing_a_player_rated_below_zero_is_no_loss() -> None:
    n, lost = absence([{"name": "A", "status": "out", "impact": -0.8}, {"name": "B", "status": "out", "impact": 0.3}])
    assert n == 2 and lost == pytest.approx(0.3)
    found = players_in_text("Premier League panel backs Yoro red despite FA overturning ban", None,
                            {1: {9: "Leny Yoro"}})
    assert status_of(found, 9) == "back"
