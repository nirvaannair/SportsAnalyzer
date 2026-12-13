"""Model review ML 5, last open point ("it adjusts 1X2 only"): each goal market has its own forward-test temperature,
fitted, judged and switched on by the same rules as 1X2, recorded with the run and undone for the pick correction."""

from types import SimpleNamespace

import pandas as pd
import pytest

from backend import forward
from tests.test_performance import _world


def test_binary_temperature_softens_sharpens_and_undoes() -> None:
    assert forward.temper_binary(0.8, 1.0) == 0.8 and forward.temper_binary(None, 1.5) is None
    soft = forward.temper_binary(0.8, 1.5)
    assert 0.5 < soft < 0.8  # softened towards 50%
    assert forward.temper_binary(0.8, 0.7) > 0.8  # sharpened
    assert forward.untemper_binary(soft, 1.5) == pytest.approx(0.8)


def test_a_run_records_and_undoes_each_markets_temperature() -> None:
    params = {"temperature": 1.2, "temperatures": {"ou25": 1.5, "btts": 1.0}}
    assert forward.run_temperature(params) == 1.2
    assert forward.run_temperature(params, "ou25") == 1.5
    assert forward.run_temperature({"temperature": 1.2}, "btts") == 1.0  # runs from before goal temperatures
    pred = SimpleNamespace(p_over25=forward.temper_binary(0.7, 1.5), p_btts=0.55)
    assert forward.untemper_goals(pred, params) == {"p_over25": pytest.approx(0.7), "p_btts": 0.55}


async def test_goal_markets_are_fitted_and_applied_on_their_own(db_session) -> None:
    from backend.database.models import AppSetting

    world = await _world(db_session)  # 80 settled matches, two models
    fitted = await forward.calibrate(db_session)
    for model in ("sharp", "dull"):
        assert set(fitted[model]["markets"]) == {"ou25", "btts"}
        assert fitted[model]["markets"]["ou25"]["n"] == world["n"]
        assert not fitted[model]["markets"]["ou25"]["active"]  # 80 matches are too few

    # Once a goal market's temperature is in use, only that market's chances change.
    value = {**fitted, "sharp": {**fitted["sharp"], "markets": {
        "ou25": {"temperature": 1.5, "active": True}, "btts": {"temperature": 1.0, "active": False}}}}
    row = await db_session.get(AppSetting, forward.CALIBRATION_KEY)
    row.value = value
    await db_session.flush()
    assert await forward.active_temperature(db_session, "sharp", "ou25") == 1.5
    assert await forward.active_temperature(db_session, "sharp", "btts") == 1.0
    preds = pd.DataFrame({"p_home": [0.5], "p_draw": [0.3], "p_away": [0.2], "p_over25": [0.8], "p_btts": [0.6]})
    out = await forward.calibrate_predictions(db_session, "sharp", preds)
    assert out["p_over25"][0] == pytest.approx(forward.temper_binary(0.8, 1.5))
    assert out["p_btts"][0] == 0.6 and out["p_home"][0] == 0.5
