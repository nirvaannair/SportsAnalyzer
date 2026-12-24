"""How results feed back (2026-12-22): new final scores trigger a prediction refresh before strategies bet, and the
Overview page's "Learning from results" card says where every score and settled bet goes."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.automation import refresh_due
from backend.core.settings import cfg


def test_new_results_refresh_the_predictions_sooner() -> None:
    now = datetime.now(UTC)
    gap = timedelta(minutes=cfg("automation.refresh_after_results_gap_minutes"))
    after = cfg("automation.refresh_after_new_results")
    assert after >= 1
    assert not refresh_due(now, now - gap * 2, None, 0, new_results=0)  # nothing new: waits for refresh_hours
    assert refresh_due(now, now - gap * 2, None, 0, new_results=after)
    assert not refresh_due(now, now - gap / 2, None, 0, new_results=after)  # a refresh takes minutes: not every cycle


def test_new_results_never_skip_the_failure_backoff(settings_override) -> None:
    now = datetime.now(UTC)
    retry = timedelta(minutes=cfg("automation.refresh_retry_minutes"))
    assert not refresh_due(now, now - timedelta(days=1), now - retry / 2, 1, new_results=50)
    settings_override({"automation": {"refresh_after_new_results": 0}})  # 0 = off
    gap = timedelta(minutes=cfg("automation.refresh_after_results_gap_minutes"))
    assert not refresh_due(now, now - gap * 2, None, 0, new_results=50)


@pytest.mark.db
async def test_the_learning_card_reports_every_feedback_loop(db_session) -> None:  # the empty test database
    from backend.evaluation.learning import learning_status

    data = await learning_status(db_session)
    assert set(data) == {"results", "predictions", "training", "correction", "bets"}
    assert data["results"]["finished"] == 0 and data["training"]["last_run"] is None
    assert data["correction"]["live_weight"] == cfg("picks.live_weight")
    assert data["training"]["every_days"] == cfg("training.retrain_every_days")
    assert data["bets"]["legs"] == data["bets"]["slips"] == {"real": {}, "paper": {}}
    assert data["training"]["waits_for"] is None


@pytest.mark.db
async def test_the_learning_card_says_why_a_due_run_waits(db_session) -> None:
    from backend.database.models import AppSetting
    from backend.evaluation.learning import learning_status

    db_session.add(AppSetting(key="automation", value={"last_cycle": {"retrain_waits_for": "a game is on"}}))
    await db_session.flush()
    assert (await learning_status(db_session))["training"]["waits_for"] == "a game is on"


def test_the_card_has_a_route() -> None:
    from backend.api.routes_bet_results import router

    assert "/api/bet-results/learning" in {getattr(r, "path", None) for r in router.routes}
