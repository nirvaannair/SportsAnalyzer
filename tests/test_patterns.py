"""Pattern finder and corrector (backend/models/patterns.py) on synthetic matches where the truth is known."""

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models import patterns as P

MODEL_P = (0.45, 0.27, 0.28)  # the model says this for every match


def synthetic(later_effect: bool = True, seasons=range(2018, 2024), n_per_season: int = 2400, seed: int = 3,
              effect=(0.60, 0.20, 0.20)) -> pd.DataFrame:
    """Two leagues; the model is right in BBB but under-rates home wins in AAA (60% happen, it says 45%).
    The last two seasons keep the effect only if `later_effect`."""
    rng = np.random.default_rng(seed)
    rows, match_id = [], 1
    seasons = list(seasons)
    for season in seasons:
        later = season in seasons[-2:]
        for i in range(n_per_season):
            league = "AAA" if i % 2 else "BBB"
            truth = effect if league == "AAA" and (later_effect or not later) else MODEL_P
            y = int(rng.choice(3, p=truth))
            rows.append({
                "match_id": match_id, "date": pd.Timestamp(f"{season}-08-01") + pd.Timedelta(days=i % 280),
                "season": season, "league": league, "tier": 1.0, "status": "finished",
                "month": float(1 + i % 12), "season_progress": (i % 280) / 280, "elo_diff": rng.normal(0, 80),
                "rating_xg_home": 1.4, "rating_xg_away": 1.1, "home_rest_days": float(3 + i % 6),
                "away_rest_days": float(3 + (i // 7) % 6),
                "y_1x2": float(y), "y_over25": float(rng.random() < 0.5), "y_btts": float(rng.random() < 0.5),
                "p_home": MODEL_P[0], "p_draw": MODEL_P[1], "p_away": MODEL_P[2], "p_over25": 0.5, "p_btts": 0.5,
            })
            match_id += 1
    return P.add_derived(pd.DataFrame(rows))


def test_benjamini_hochberg() -> None:
    p = np.array([0.01, 0.04, 0.03, 0.5])
    q = P.bh(p)
    # sorted: 0.01*4/1=0.04, 0.03*4/2=0.06, 0.04*4/3=0.0533 -> monotone: 0.04, 0.0533, 0.0533, 0.5
    assert q == pytest.approx([0.04, 0.05333333, 0.05333333, 0.5])
    assert len(P.bh(np.array([]))) == 0


def test_finds_and_confirms_a_persistent_pattern() -> None:
    mined = P.mine(synthetic(later_effect=True))
    assert mined["discovery_seasons"] == [2018, 2019, 2020, 2021] and mined["confirm_seasons"] == [2022, 2023]
    league = [f for f in mined["findings"] if f.conditions == [("league", 0)] and f.selection == "home"]
    assert league, "the planted league pattern must be found"
    f = league[0]
    assert f.labels == ["AAA"] and f.discovery["gap"] == pytest.approx(0.15, abs=0.03)
    assert f.confirmed and f.confirmation["ll_gain"] > 0
    assert "under-rates a home win" in f.text()
    # nothing planted in BBB: no confirmed home-win pattern about it alone
    assert not any(x.confirmed and x.conditions == [("league", 1)] and x.selection == "home" for x in mined["findings"])


def test_does_not_confirm_a_pattern_that_disappears() -> None:
    mined = P.mine(synthetic(later_effect=False))
    league = [f for f in mined["findings"] if f.conditions == [("league", 0)] and f.selection == "home"]
    assert league and not league[0].confirmed


def test_pairs_must_say_more_than_their_halves() -> None:
    mined = P.mine(synthetic())
    singles = {(f.selection, tuple(f.conditions)): f.discovery["gap"] for f in mined["findings"] if len(f.conditions) == 1}
    from backend.core.settings import cfg

    for f in (f for f in mined["findings"] if len(f.conditions) == 2):
        for half in f.conditions:
            parent = singles.get((f.selection, (half,)))
            if parent is not None:
                assert abs(f.discovery["gap"]) >= abs(parent) + cfg("patterns.pair_min_extra") - 1e-12


def test_corrector_without_patterns_changes_little_on_a_calibrated_model() -> None:
    frame = synthetic(effect=MODEL_P)  # the model is right everywhere
    params = P.fit_corrector(frame, [], "1x2")
    assert params["slope"] == pytest.approx(1.0, abs=0.1)
    fixed = P.apply_corrector(params, frame)
    assert np.abs(fixed - np.array(MODEL_P)).max() < 0.02


def test_corrector_learns_a_planted_shift_and_reports_its_effect() -> None:
    frame = synthetic()
    mined = P.mine(frame)
    inputs = P.confirmed_by_market(mined["findings"])
    assert inputs["1x2"]
    params = P.fit_corrector(frame, inputs["1x2"], "1x2")
    fixed = P.apply_corrector(params, frame)
    aaa = (frame["league"] == "AAA").to_numpy()
    assert fixed[aaa, 0].mean() > 0.55 and fixed[~aaa, 0].mean() < 0.5
    assert P.market_logloss(frame.assign(p_home=fixed[:, 0], p_draw=fixed[:, 1], p_away=fixed[:, 2]), "1x2").mean() \
        < P.market_logloss(frame, "1x2").mean()
    hits = P.matched_patterns(params, frame.iloc[:4])
    aaa_rows = [i for i in range(4) if frame["league"].iloc[i] == "AAA"]
    assert all(any(h["selection"] == "home" and h["effect"] > 0 for h in hits[i]) for i in aaa_rows)


def test_walk_forward_only_uses_earlier_seasons(monkeypatch) -> None:
    frame = synthetic(seasons=range(2016, 2024), n_per_season=900)
    seen = []
    real = P.mine

    def spy(train):
        seen.append(int(train["season"].max()))
        return real(train)

    monkeypatch.setattr(P, "mine", spy)
    evaluation = P.walk_forward(frame)
    tested = [s["season"] for s in evaluation["seasons"]]
    assert tested == [2021, 2022, 2023]
    assert seen == [s - 1 for s in tested]  # each season's patterns come from the seasons before it
    assert evaluation["markets"]["1x2"]["gain"] > 0  # the planted pattern helps on held-out seasons


def test_decide_adopts_only_real_improvements() -> None:
    def market(gain, ece_raw=0.02, ece_corr=0.015, better=3):
        return {"n": 1000, "logloss_raw": 1.0, "logloss_corrected": 1.0 - gain, "gain": gain, "ece_raw": ece_raw,
                "ece_corrected": ece_corr, "seasons_better": better, "seasons": 3}

    decision = P.decide({"markets": {"1x2": market(0.001), "ou25": market(0.0001), "btts": market(0.001, 0.01, 0.02)}})
    assert decision["1x2"]["adopt"] and "lowers held-out log loss" in decision["1x2"]["why"]
    assert not decision["ou25"]["adopt"] and "below" in decision["ou25"]["why"]
    assert not decision["btts"]["adopt"] and "calibration got worse" in decision["btts"]["why"]
    assert not P.decide({"markets": {"1x2": market(0.001, better=1)}})["1x2"]["adopt"]
    assert not P.decide({})["ou25"]["adopt"]


def test_never_reads_prices() -> None:
    from backend.models.data import OddsLeakError

    frame = synthetic(n_per_season=50)
    with pytest.raises(OddsLeakError):
        P.prepare(frame, frame[["match_id", *P.PROB_COLUMNS]].assign(avg_price_home=2.0))


# ----------------------------------------------------------------------------- season context features

def _context_matches() -> pd.DataFrame:
    rows, mid = [], 1
    # 2020: team 1 in tier 2, team 2 in tier 1; 2021: team 1 up, team 2 down, team 3 new in tier 2
    plan = {2020: [("L1", 1, 2, 4), ("L2", 2, 1, 5)], 2021: [("L1", 1, 1, 4), ("L2", 2, 2, 3), ("L2", 2, 3, 5)]}
    for season, fixtures in plan.items():
        for league, tier, team, opp in fixtures:
            for k in range(3):
                rows.append({"match_id": mid, "date": pd.Timestamp(f"{season}-09-0{k + 1}"), "season": season,
                             "league": league, "tier": tier, "home_id": team, "away_id": opp, "status": "finished",
                             "home_goals": 1, "away_goals": 1})
                mid += 1
    return pd.DataFrame(rows)


def test_promoted_and_relegated_are_known_before_the_season() -> None:
    from backend.models.features import _season_context

    out = _season_context(_context_matches()).set_index("match_id")
    m = _context_matches().set_index("match_id")
    first = m.index[m["season"] == 2020]
    assert out.loc[first, "home_promoted"].isna().all()  # first season: unknown
    s21 = m[m["season"] == 2021]
    assert (out.loc[s21.index[s21["home_id"] == 1], "home_promoted"] == 1).all()
    assert (out.loc[s21.index[s21["home_id"] == 2], "home_relegated"] == 1).all()
    assert (out.loc[s21.index[s21["home_id"] == 3], "home_promoted"] == 1).all()  # came from below our data


def test_league_goals_this_season_uses_earlier_days_only(monkeypatch) -> None:
    import backend.models.features as F

    real = F.cfg
    monkeypatch.setattr(F, "cfg", lambda key: 2 if key == "features.league_goals_min_matches" else real(key))
    days = [pd.Timestamp("2021-09-01")] * 2 + [pd.Timestamp("2021-09-02")] * 2 + [pd.Timestamp("2021-09-03")]
    goals = [(2, 2), (0, 0), (3, 0), (1, 0), (5, 5)]
    m = pd.DataFrame([{"match_id": i + 1, "date": d, "season": 2021, "league": "L1", "tier": 1, "home_id": i * 2,
                       "away_id": i * 2 + 1, "status": "finished", "home_goals": h, "away_goals": a}
                      for i, (d, (h, a)) in enumerate(zip(days, goals, strict=True))])
    out = F._season_context(m).set_index("match_id")["league_goals_season"]
    assert out.loc[[1, 2]].isna().all()  # nothing earlier
    assert out.loc[3] == pytest.approx(2.0) and out.loc[4] == pytest.approx(2.0)  # day 1 only: (4 + 0) / 2
    assert out.loc[5] == pytest.approx((4 + 0 + 3 + 1) / 4)  # its own day (10 goals) is not counted


def test_new_inputs_have_plain_words_and_a_group() -> None:
    from backend.api.routes_live import describe
    from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS

    for column in FEATURE_GROUPS["context"]:
        assert column in FEATURE_COLUMNS
        assert describe(column)["kind"] == "Season context"
    assert describe("home_promoted")["label"] == "promoted last season"


def test_context_group_is_only_tested_when_a_pattern_proposes_it(monkeypatch) -> None:
    import backend.models.ml as ml
    from backend import training
    from backend.models.features import FEATURE_COLUMNS

    n = 600
    feats = pd.DataFrame(np.nan, index=range(n), columns=list(FEATURE_COLUMNS))
    feats["match_id"] = range(n)
    feats["date"] = pd.Timestamp("2018-08-01") + pd.to_timedelta(np.arange(n) * 3, unit="D")
    feats["season"] = 2018 + np.arange(n) // 120
    feats["status"], feats["y_1x2"], feats["league"] = "finished", 0.0, "AAA"
    feats["home_promoted"] = 1.0
    tested = []

    def fake_walk_forward(data, family, first, report, per_league=False):
        tested.append(int(data["home_promoted"].notna().any()))
        rows = data[data["season"] >= first]
        return {"global": pd.DataFrame({"match_id": rows["match_id"], "p_home": 0.5, "p_draw": 0.25, "p_away": 0.25})}, None

    class Report:
        def stage(self, *a):
            pass

        def finish_model(self):
            pass

    monkeypatch.setattr(ml, "walk_forward", fake_walk_forward)
    _, info = training.select_feature_groups(feats, Report(), proposed=set())
    assert info["groups"]["context"]["why"] == "not proposed by the pattern finder" and sum(tested) == 0
    tested.clear()
    _, info = training.select_feature_groups(feats, Report(), proposed={"context"})
    # once per random seed (model review ML 3)
    assert info["groups"]["context"]["why"] in ("helped", "did not help") and sum(tested) == cfg("training.auto_select_seeds")
