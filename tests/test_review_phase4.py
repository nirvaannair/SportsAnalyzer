"""Phase 4 of the 2026-12-06 code review (docs/review-phases.md): settlement and self-healing need no person.

L3 void matches; L4 reused process ids and stuck runs; L5 match times in the league's zone; L6 step timeouts and a
loop that restarts itself; L7 one result source can't stop the others, duplicate rows are merged; L8 score
corrections are decided again; L9 the pick correction on the untempered chance; L10 pattern runs back off; L11 the
smaller items; D1/D7 collector tasks queue themselves again; D3 a parse failure keeps the answer; D4 the per-minute
limit is not the day's quota; D5 one copy of each background loop.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend import automation, forward, settlement
from backend.collector import engine as collector
from backend.collector.fdorg_matches import parse_matches
from backend.collector.providers import PROVIDERS
from backend.core import process, supervisor
from backend.core.matchtime import earliest_league_today, kicked_off, kickoff_time, league_today
from backend.core.settings import cfg
from backend.database.models import (
    CollectorTask,
    ForwardPrediction,
    Match,
    ModelRun,
    ProviderEntityMapping,
    ProviderUsage,
    RawProviderObservation,
    ScrapeRun,
    StakeOrder,
    StrategyBet,
    TrainingRun,
)
from backend.evaluation import picks
from backend.ingestion.fdcuk import season_start_for
from backend.results import _save_state, _state, parse_stake_result
from backend.scraping.auto import hung
from backend.strategies import engine
from tests.test_bet_results import _multi, _setup
from tests.test_review_phase2a import _order, _slip


async def _get(session, model, id_):
    return (await session.execute(select(model).where(model.id == id_).execution_options(
        populate_existing=True))).scalar_one_or_none()


# ----------------------------------------------------------------------------- L3: void matches

def test_status_words_are_read_per_source_in_any_case() -> None:
    assert settlement.source_state("api_football", "CANC") == "void"
    assert settlement.source_state("football_data_org", "awarded") == "void"
    assert settlement.source_state("espn", "STATUS_POSTPONED") == "postponed"
    assert settlement.source_state("api_football", "FT") is None
    assert settlement.source_state("api_football", None) is None


def test_a_multi_settles_as_stake_does() -> None:
    assert settlement.multi_settlement(["won", "void"], [2.5, 2.0]) == ("won", 2.5)  # a void leg counts at 1.0
    assert settlement.multi_settlement(["void", "void"], [2.5, 2.0]) == ("void", 1.0)
    assert settlement.multi_settlement(["lost", None], [2.5, 2.0]) == ("lost", 0.0)  # lost as soon as one leg lost
    assert settlement.multi_settlement(["won", None], [2.5, 2.0]) is None


async def test_a_cancelled_match_voids_paper_slips_and_counts_at_one_in_a_multi(db_session) -> None:
    s = await _setup(db_session)
    assert await settlement.apply_status(db_session, s["m2"].id, "api_football", "CANC") == "void"
    assert s["m2"].status == settlement.VOID
    single = _slip(s, None, match_key="m2", mode="paper", stake=1.0)
    multi = _multi(s, "paper")
    multi.legs = [{**multi.legs[0], "selection": "away"}, multi.legs[1]]  # m1 ended 0-2: the away leg won
    db_session.add_all([single, multi])
    await db_session.flush()
    await engine.settle(db_session)
    assert (single.status, single.profit) == ("void", 0.0)
    assert multi.status == "won" and multi.profit == pytest.approx(1.0 * (2.5 - 1))  # paid on the other leg only


async def test_a_finished_match_is_never_made_void(db_session) -> None:
    s = await _setup(db_session)
    assert await settlement.apply_status(db_session, s["m1"].id, "api_football", "AWD") == "finished"
    assert s["m1"].status == "finished"


async def test_no_result_long_after_kickoff_voids_paper_but_not_real_slips(db_session) -> None:
    s = await _setup(db_session)
    s["m2"].kickoff_at = datetime.now(UTC) - timedelta(hours=cfg("results.no_result_void_hours") + 1)
    order = _order("placed")
    db_session.add(order)
    await db_session.flush()
    paper = _slip(s, None, match_key="m2", mode="paper")
    real = _slip(s, order, match_key="m2", market="ou25", selection="over")
    db_session.add_all([paper, real])
    await db_session.flush()
    await engine.settle(db_session)
    assert paper.status == "void"
    assert real.status == "open"  # Stake decides what it pays
    assert "no result" in settlement.void_reason(s["m2"], None)
    assert settlement.void_reason(s["m2"], None, real=True) is None


async def test_a_postponed_match_waits_before_it_is_void(db_session) -> None:
    s = await _setup(db_session)
    assert await settlement.apply_status(db_session, s["m2"].id, "espn", "STATUS_POSTPONED") == "postponed"
    assert s["m2"].status == "scheduled"  # it may still be moved and played
    assert settlement.void_reason(s["m2"], None) is None  # kicked off 4 h ago
    later = datetime.now(UTC) + timedelta(hours=cfg("results.postponed_void_hours"))
    assert "postponed" in settlement.void_reason(s["m2"], None, later)


async def test_a_queued_order_on_a_cancelled_match_is_rejected(db_session) -> None:
    s = await _setup(db_session)
    s["m2"].kickoff_at = datetime.now(UTC) + timedelta(days=1)
    await settlement.apply_status(db_session, s["m2"].id, "football_data_org", "CANCELLED")
    order = _order("approved")
    db_session.add(order)
    await db_session.flush()
    slip = _slip(s, order, match_key="m2")
    db_session.add(slip)
    await db_session.flush()
    await engine.settle(db_session)
    assert order.status == "rejected" and order.status_detail.startswith("Void:")
    assert (slip.status, slip.profit) == ("void", 0.0)


async def test_the_forward_test_leaves_void_matches_out(db_session) -> None:
    s = await _setup(db_session)
    now = datetime.now(UTC)
    fp = ForwardPrediction(match_id=s["m2"].id, model="blend", kickoff_at=s["m2"].kickoff_at, first_seen_at=now,
                           updated_at=now, p_home=0.4, p_draw=0.3, p_away=0.3)
    db_session.add(fp)
    await settlement.apply_status(db_session, s["m2"].id, "api_football", "ABD")
    await db_session.flush()
    assert await forward.settle(db_session) == 1
    assert fp.outcome == "void" and fp.logloss_1x2 is None


# ----------------------------------------------------------------------------- L4: reused process ids

def test_a_process_created_after_the_run_started_is_not_the_runs() -> None:
    me = os.getpid()
    assert process.run_alive(me) and process.run_alive(me, datetime.now(UTC))
    assert not process.run_alive(me, datetime(2020, 1, 1, tzinfo=UTC))  # the id was "reused" by this test process
    assert not process.kill_run(me, datetime(2020, 1, 1, tzinfo=UTC))  # so it is never killed
    assert not process.run_alive(None) and process.started_at(None) is None


async def test_dead_and_hung_training_runs_are_failed_by_themselves(db_session, monkeypatch) -> None:
    from backend.scraping import run as scraping_run

    old = datetime.now(UTC) - timedelta(days=3)
    reused = TrainingRun(models=["xgb"], status="running", pid=os.getpid(), started_at=old)
    db_session.add(reused)
    await db_session.flush()
    assert reused.id in await automation.fail_dead_training_runs(db_session)
    assert reused.status == "failed" and "stopped" in reused.message

    killed = []
    monkeypatch.setattr(scraping_run, "pid_alive", lambda pid, started=None: True)
    monkeypatch.setattr(process, "kill_run", lambda pid, started: killed.append(pid) or True)
    stuck = TrainingRun(models=["xgb"], status="running", pid=4242,
                        started_at=datetime.now(UTC) - timedelta(hours=cfg("training.max_hours") + 1))
    db_session.add(stuck)
    await db_session.flush()
    assert stuck.id in await automation.fail_dead_training_runs(db_session)
    assert killed == [4242] and "hung" in stuck.message


def test_a_crawl_without_a_heartbeat_or_past_its_limit_is_hung() -> None:
    now = datetime.now(UTC)
    beat = (now - timedelta(minutes=1)).isoformat()
    fine = ScrapeRun(spider="espn_matches", status="running", started_at=now - timedelta(hours=10),
                     stats={"beat_at": beat})
    assert hung(fine, now) is None  # espn_matches may run long while it keeps beating
    silent = ScrapeRun(spider="espn_matches", status="running", started_at=now - timedelta(hours=1), stats={})
    assert "No sign of life" in hung(silent, now)
    long = ScrapeRun(spider="other", status="running", started_at=now - timedelta(
        hours=cfg("scraper.max_hours")["default"] + 1), stats={"beat_at": beat})
    assert "Still running" in hung(long, now)


# ----------------------------------------------------------------------------- L5: the league's own day

def test_today_is_the_leagues_day_not_the_laptops() -> None:
    evening = datetime(2026, 12, 8, 19, 30, tzinfo=UTC)  # 01:00 on the 9th in India
    assert league_today("ENG1", evening) == date(2026, 12, 8)
    assert earliest_league_today(evening) == date(2026, 12, 8)
    assert not kicked_off(None, date(2026, 12, 8), "ENG1", evening)  # an evening match without a time
    assert kicked_off(None, date(2026, 12, 7), "ENG1", evening)
    at = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
    assert not kicked_off(at, date(2026, 12, 8), "ENG1", evening) and kicked_off(at, date(2026, 12, 8), "ENG1", at)
    assert kickoff_time(None, date(2026, 7, 1), "ENG1") == datetime(2026, 6, 30, 23, 0, tzinfo=UTC)  # BST


# ----------------------------------------------------------------------------- L6: nothing hangs or stays down

async def test_a_step_that_hangs_is_cancelled(settings_override) -> None:
    settings_override({"automation": {"step_timeout_minutes": {"default": 0.001}}})

    async def slow():
        await asyncio.sleep(5)

    with pytest.raises(TimeoutError):
        await automation.step("slow_step", slow)


def test_the_cycle_is_never_a_tight_loop(settings_override) -> None:
    settings_override({"automation": {"cycle_minutes": 0}})
    assert automation.cycle_seconds() == cfg("automation.min_cycle_minutes") * 60


async def test_a_loop_that_stops_is_started_again(monkeypatch, settings_override) -> None:
    settings_override({"background": {"loop_restart_seconds": 0}})

    @asynccontextmanager
    async def got_it(name):
        yield True

    monkeypatch.setattr(supervisor, "single_copy", got_it)
    runs = []

    async def body():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("boom")
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await supervisor.supervised("Test loop", "automation", "test", body)
    assert len(runs) == 3


def test_queries_have_a_time_limit() -> None:
    from backend.database.engine import engine as app_engine

    assert cfg("database.statement_timeout_seconds") < cfg("database.command_timeout_seconds")
    assert app_engine.dialect is not None  # created with the settings' timeouts (connect_args)


# ----------------------------------------------------------------------------- D5: one copy of each loop

async def test_only_one_process_holds_a_loop(test_database_url, monkeypatch) -> None:
    if test_database_url is None:
        pytest.skip("Docker Postgres is not running")
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from backend.database import engine as database

    test_engine = create_async_engine(test_database_url, poolclass=NullPool)
    monkeypatch.setattr(database, "engine", test_engine)
    try:
        async with supervisor.single_copy("sportsanalyzer.test_loop") as first:
            async with supervisor.single_copy("sportsanalyzer.test_loop") as second:
                assert first and not second
        async with supervisor.single_copy("sportsanalyzer.test_loop") as again:
            assert again  # released when the first copy ended
    finally:
        await test_engine.dispose()


# ----------------------------------------------------------------------------- L7: sources and duplicate rows

async def test_one_failing_result_source_does_not_stop_the_others(db_session, monkeypatch) -> None:
    from backend import results
    from tests.test_review_phase2a import _Factory

    ran = []

    async def fails(session):
        raise RuntimeError("ESPN down")

    async def works(session):
        ran.append("fdorg")
        return {"updated": 1}

    monkeypatch.setattr(results, "SOURCES", (("espn", fails), ("fdorg", works)))
    await _save_state(db_session, {"fdcuk_at": datetime.now(UTC).isoformat()})  # not due
    report = await results.cycle(_Factory(db_session))
    assert ran == ["fdorg"] and "ESPN down" in report["espn"]["error"]
    state = await _state(db_session)
    assert "ESPN down" in state["espn_error"]["error"] and state["fdorg_last"]["updated"] == 1


async def test_a_moved_match_is_merged_into_the_row_already_on_its_new_date(db_session) -> None:
    s = await _setup(db_session)
    m2 = s["m2"]
    day = m2.match_date + timedelta(days=7)
    keep = Match(competition_id=m2.competition_id, season_id=m2.season_id, match_date=day, home_team_id=m2.home_team_id,
                 away_team_id=m2.away_team_id, status="scheduled")
    db_session.add(keep)
    await db_session.flush()
    now = datetime.now(UTC)
    for match in (m2, keep):
        db_session.add(ForwardPrediction(match_id=match.id, model="blend", first_seen_at=now, updated_at=now,
                                         p_home=0.4, p_draw=0.3, p_away=0.3))
    single = _slip(s, None, match_key="m2", mode="paper")
    multi = _multi(s, "paper")
    db_session.add_all([single, multi])
    db_session.add(ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="99",
                                         provider_label="Cottbus v Aue", status="matched", canonical_id=m2.id))
    await db_session.flush()
    drop_id = m2.id
    moved = await settlement.merge_match(db_session, drop_id, keep.id)
    assert moved["mappings"] == 1 and moved["slip_legs"] == 1
    assert await _get(db_session, Match, drop_id) is None
    assert len((await db_session.execute(select(ForwardPrediction).where(
        ForwardPrediction.match_id == keep.id))).scalars().all()) == 1  # its own copy kept, not doubled
    assert (await _get(db_session, StrategyBet, single.id)).match_id == keep.id
    legs = (await _get(db_session, StrategyBet, multi.id)).legs
    assert [leg["match_id"] for leg in legs] == [s["m1"].id, keep.id]


# ----------------------------------------------------------------------------- L8: score corrections

async def test_a_corrected_score_opens_paper_slips_and_the_forward_test_again(db_session) -> None:
    s = await _setup(db_session)
    order = _order("placed")
    db_session.add(order)
    await db_session.flush()
    now = datetime.now(UTC)
    paper = _slip(s, None, mode="paper", status="lost", profit=-2.0, settled_at=now)
    real = _slip(s, order, market="ou25", selection="over", status="lost", profit=-2.0, settled_at=now)
    fp = ForwardPrediction(match_id=s["m1"].id, model="blend", first_seen_at=now, updated_at=now, p_home=0.4,
                           p_draw=0.3, p_away=0.3, outcome="away", settled_at=now, logloss_1x2=1.2)
    db_session.add_all([paper, real, fp])
    await db_session.flush()
    await settlement.record_score_change(db_session, s["m1"].id, (0, 2), (2, 2), "football-data.co.uk")
    counts = await settlement.redecide(db_session, {s["m1"].id})
    assert counts["slips_reopened"] == 1 and counts["forward_reopened"] == 1
    assert paper.status == "open" and real.status == "lost"  # a real slip follows Stake's own result
    assert fp.settled_at is None and fp.outcome is None
    changes = (await db_session.execute(text("SELECT value FROM app_settings WHERE key = 'score_changes'"))).scalar()
    assert changes["changes"][-1]["new"] == [2, 2]


# ----------------------------------------------------------------------------- L9: the untempered chance

def test_untempering_undoes_the_temperature() -> None:
    probs = np.array([[0.5, 0.3, 0.2]])
    tempered = forward.apply_temperature(probs, 1.4)[0]
    assert np.allclose(forward.untemper_1x2(*tempered, 1.4), probs[0])
    assert forward.untemper_1x2(0.5, 0.3, 0.2, None) == (0.5, 0.3, 0.2)
    assert forward.run_temperature({"temperature": 1.4}) == 1.4 and forward.run_temperature({}) == 1.0


async def test_the_pick_correction_is_applied_to_the_untempered_chance(db_session, monkeypatch,
                                                                       settings_override) -> None:
    settings_override({"picks": {"apply_to_strategies": True}})
    state = {"active": True, "pooled": {"a": 0.1, "b": 0.8}}

    async def load(session):
        return state

    monkeypatch.setattr(picks, "load_state", load)
    fix = await picks.corrector(db_session)
    assert fix("blend", "1x2", "ENG1", 0.4, 0.5) == pytest.approx(picks.corrected(state, "blend", "1x2", "ENG1", 0.5))
    assert fix("blend", "1x2", "ENG1", 0.4) == pytest.approx(picks.corrected(state, "blend", "1x2", "ENG1", 0.4))


# ----------------------------------------------------------------------------- L10: pattern runs back off

def test_failed_pattern_runs_wait_longer_each_time() -> None:
    now = datetime.now(UTC)
    failed = [SimpleNamespace(status="failed", finished_at=now, created_at=now) for _ in range(3)]
    base = cfg("patterns.retry_after_failed_minutes")
    again = automation.retry_wait(failed, 30, "patterns.retry_after_failed_minutes")
    assert again == now + timedelta(minutes=base * 4)
    assert automation.retry_wait([SimpleNamespace(status="finished")], 30, "patterns.retry_after_failed_minutes") is None


# ----------------------------------------------------------------------------- L11: the smaller items

def test_ninety_minute_scores_and_stakes_words_in_any_case() -> None:
    payload = {"matches": [{"id": 1, "utcDate": "2026-12-01T20:00:00Z", "status": "FINISHED",
                            "score": {"duration": "EXTRA_TIME", "fullTime": {"home": 2, "away": 1},
                                      "regularTime": {"home": 1, "away": 1}}}]}
    parsed = parse_matches(payload)[0]
    assert (parsed["home_goals"], parsed["away_goals"]) == (1, 1)

    def answer(status):
        return {"fixture": {"id": "f", "status": "ended", "eventStatus": {
            "matchStatus": status, "homeScore": 2, "awayScore": 1}}}

    assert parse_stake_result(answer("Ended"))["final"]
    after_extra = parse_stake_result(answer("AET"))
    assert after_extra["extra_time"] and not after_extra["final"]  # not the 90-minute score


async def test_api_football_gives_the_ninety_minute_score(db_session) -> None:
    s = await _setup(db_session)
    m2 = s["m2"]
    day = m2.match_date.isoformat()
    db_session.add(ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="77",
                                         provider_label="Cottbus v Aue", status="matched", canonical_id=m2.id))
    db_session.add(RawProviderObservation(
        provider_name="api_football", endpoint="fixtures", request_id=str(uuid4()), entity_type="fixtures",
        requested_at=datetime.now(UTC), received_at=datetime.now(UTC), request_parameters={"league": 1, "season": 2026},
        response_headers={}, payload_format="json", payload_hash="h", status="stored", http_status=200,
        payload={"response": [{"fixture": {"id": 77, "date": f"{day}T15:00:00+00:00", "status": {"short": "AET"}},
                               "goals": {"home": 2, "away": 1}, "score": {"fulltime": {"home": 1, "away": 1}}}]}))
    await db_session.flush()
    from backend.collector.af_details import apply_results

    await apply_results(db_session, today=m2.match_date)
    match = await _get(db_session, Match, m2.id)
    assert (match.home_goals, match.away_goals) == (1, 1)


async def test_one_live_run_per_model(db_session) -> None:
    db_session.add(ModelRun(model="phase4", kind="live"))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(ModelRun(model="phase4", kind="live"))
            await db_session.flush()
    db_session.add(ModelRun(model="phase4", kind="backtest"))  # back-tests are many
    await db_session.flush()


async def test_the_results_state_is_merged_not_overwritten(db_session) -> None:
    await _save_state(db_session, {"stake_statuses_seen": {"ended": 1}})
    await _save_state(db_session, {"espn_last": {"updated": 2}})
    state = await _state(db_session)
    assert state["stake_statuses_seen"] == {"ended": 1} and state["espn_last"] == {"updated": 2}


def test_the_pick_correction_is_checked_on_later_matches_only() -> None:
    rng = np.random.default_rng(0)
    n = 200
    frame = pd.DataFrame({"match_id": range(n), "date": pd.date_range("2026-01-01", periods=n),
                          "market": "1x2", "selection": "home", "model": "blend", "league": "ENG1",
                          "p": rng.uniform(0.2, 0.8, n)})
    frame["won"] = rng.uniform(size=n) < frame["p"] * 0.7
    cv = picks.cross_validate(frame.sample(frac=1, random_state=1))  # row order doesn't matter, dates do
    shuffled = frame.sample(frac=1, random_state=1)
    first = shuffled["date"] < frame["date"].iloc[n // cfg("picks.cv_folds")]
    assert np.allclose(cv[first.to_numpy()], shuffled["p"][first])  # nothing earlier to learn from
    assert not np.allclose(cv[~first.to_numpy()], shuffled["p"][~first])


def test_the_automatic_backtests_are_on() -> None:
    assert cfg("training.refresh_statistical_backtests") is True


# ----------------------------------------------------------------------------- D1, D7: tasks queue themselves again

def test_retries_back_off_and_stop_growing() -> None:
    base = cfg("collector.retry_backoff_minutes")
    assert collector.retry_delay(1) == timedelta(minutes=base)
    assert collector.retry_delay(3) == timedelta(minutes=base * 4)
    assert collector.retry_delay(50) == timedelta(hours=cfg("collector.retry_backoff_max_hours"))


async def test_failed_and_unavailable_tasks_are_queued_again_by_themselves(db_session) -> None:
    now = datetime.now(UTC)
    old = now - timedelta(days=cfg("collector.unavailable_retry_days") + 1)
    season = season_start_for(now.date())

    def task(n, status, **extra):
        return CollectorTask(provider="api_football", kind="phase4_test", endpoint=f"x/{n}", label="t", priority=1,
                             status=status, attempts=3, **extra)

    due = task(1, "failed", retry_at=now - timedelta(minutes=1))
    later = task(2, "failed", retry_at=now + timedelta(hours=1))
    current = task(3, "unavailable", params={"season": str(season)}, done_at=old)
    past = task(4, "unavailable", params={"season": "2010"}, done_at=old)
    db_session.add_all([due, later, current, past])
    await db_session.flush()
    await collector.requeue_stuck(db_session, now)
    states = {t.id: (await _get(db_session, CollectorTask, t.id)).status for t in (due, later, current, past)}
    assert states == {due.id: "pending", later.id: "failed", current.id: "pending", past.id: "unavailable"}


def test_failed_requests_stay_on_the_health_card() -> None:
    now = datetime.now(UTC)
    status = collector.health(master=True, enabled=True, configured=True, paused_until=None, reason=None, waiting=0,
                              failed=4, last_request=now, last_outcome="ok", last_error=None, errors_today=0, used=1,
                              budget=100, running_since=now - timedelta(hours=1), now=now)
    assert "4 failed" in status["text"]


def test_the_per_minute_limit_is_a_short_wait() -> None:  # D4
    outcome, _ = collector.classify("api_football", 200, {"errors": {
        "rateLimit": "Too many requests. Your rate limit is 10 requests per minute."}})
    assert outcome == "retry"
    outcome, _ = collector.classify("api_football", 200, {"errors": {
        "requests": "You have reached the request limit for the day"}})
    assert outcome == "quota"


async def test_a_network_error_waits_and_never_gives_up(db_session) -> None:
    def refuse(request):
        raise httpx.ConnectError("offline")

    task = CollectorTask(provider="api_football", kind="phase4_test", endpoint="fixtures", label="t", priority=1,
                         status="pending", attempts=cfg("collector.max_attempts") + 5, params={"league": 1})
    db_session.add(task)
    await db_session.flush()
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        assert await collector.run_task(db_session, PROVIDERS["api_football"], task, client) == "retry"
    assert task.status == "pending" and task.retry_at > datetime.now(UTC)


# ----------------------------------------------------------------------------- D3: the answer is kept

async def test_a_parse_failure_keeps_the_answer_and_parses_it_again_later(db_session, monkeypatch) -> None:
    async def broken(session, provider, task, payload):
        raise ValueError("unexpected shape")

    monkeypatch.setattr(collector, "_after_store", broken)
    task = CollectorTask(provider="api_football", kind="phase4_test", endpoint="fixtures", label="t", priority=1,
                         status="pending", params={"league": 1, "season": 2026})
    db_session.add(task)
    await db_session.flush()

    def answer(request):
        return httpx.Response(200, json={"errors": [], "response": [{"fixture": {"id": 1}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        assert await collector.run_task(db_session, PROVIDERS["api_football"], task, client) == "ok"
    await db_session.flush()
    raw = (await db_session.execute(select(RawProviderObservation).where(
        RawProviderObservation.request_parameters == {"league": 1, "season": 2026}))).scalar_one()
    assert raw.status == collector.PARSE_FAILED and "unexpected shape" in raw.error_message
    assert task.status == "done"  # never fetched again
    used = (await db_session.execute(select(ProviderUsage).where(ProviderUsage.provider == "api_football"))).scalar_one()
    assert used.requests >= 1

    parsed = []

    async def fixed(session, provider, task, payload):
        parsed.append(payload)

    monkeypatch.setattr(collector, "_after_store", fixed)
    assert (await collector.reparse_failed(db_session))["reparsed"] == 1
    assert raw.status == "stored" and parsed == [raw.payload]


async def test_a_queued_order_on_a_later_match_without_a_time_waits(db_session) -> None:
    """L3/L5: a queued order is ended only by a void status or the match starting, judged in the league's zone."""
    s = await _setup(db_session)
    s["m2"].kickoff_at, s["m2"].match_date = None, datetime.now(UTC).date() + timedelta(days=2)
    order = _order("pending_approval")
    db_session.add(order)
    await db_session.flush()
    db_session.add(_slip(s, order, match_key="m2"))
    await db_session.flush()
    await engine.settle(db_session)
    assert (await _get(db_session, StakeOrder, order.id)).status == "pending_approval"  # not started, not void
