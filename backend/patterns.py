"""The self-improvement loop around the pattern finder (backend/models/patterns.py).

A run:
  1. loads every finished match the betting model predicted out of sample: its walk-forward backtest
     (each season predicted by models trained on earlier seasons) and its locked forward-test predictions
     (the chance it gave before the pattern corrector, if one was applied);
  2. mines patterns (found on earlier seasons, confirmed on the latest ones) and remembers them in the
     `patterns` table with their history (`pattern_findings`), marking those that stopped holding as faded;
  3. tests the corrector walk-forward and decides per market whether it beats the raw model
     (`pattern_runs.decision`, with the numbers);
  4. fits the live corrector on everything and proposes candidate input groups that confirmed patterns
     point to (the training's auto-selection tests them, backend/training.py).

Runs at the end of every training run (inside it) and from the automation loop as results settle (in its
own process: `python -m backend.patterns --run-id N`). Live predictions of the betting model go through
`apply_live`, which changes only the markets whose corrector was adopted and records what it did for the
Live analysis page. Learns from real results and the model's own chances only; never odds.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    ForwardPrediction,
    ModelRun,
    Pattern,
    PatternFinding,
    PatternRun,
    Prediction,
    TrainingRun,
)

LOG_DIR = PROJECT_ROOT / "data" / "patterns"
ACTIVE = ("queued", "running")
log = logging.getLogger("sportsanalyzer.patterns")
LIVE_KEY = "pattern_live"
PROPOSALS_KEY = "pattern_proposals"


def target_model() -> str:
    return cfg("patterns.model") or cfg("strategies.default_model")


def log_path(run_id: int) -> Path:
    return LOG_DIR / f"run_{run_id}.log"


# ----------------------------------------------------------------------------- data

async def load_predictions(session, model: str) -> pd.DataFrame:
    """Out-of-sample predictions of `model` for finished matches: its latest walk-forward backtest, plus
    forward-test predictions of matches the backtest doesn't cover (pre-correction chances)."""
    from backend.models.patterns import PROB_COLUMNS

    run_id = (await session.execute(select(func.max(ModelRun.id)).where(
        ModelRun.model == model, ModelRun.kind == "backtest"))).scalar_one()
    rows = []
    if run_id is not None:
        rows = (await session.execute(select(Prediction.match_id, *(getattr(Prediction, c) for c in PROB_COLUMNS))
                                      .where(Prediction.run_id == run_id))).all()
    backtest = pd.DataFrame(rows, columns=["match_id", *PROB_COLUMNS]).assign(source="backtest")
    forward_rows = []
    for fp in (await session.execute(select(ForwardPrediction).where(
            ForwardPrediction.model == model, ForwardPrediction.settled_at.is_not(None)))).scalars():
        raw = fp.raw or {}
        base = raw.get("pattern_raw") or {}
        values = {c: base.get(c) for c in PROB_COLUMNS} if base else {
            "p_home": raw.get("p_home", fp.p_home), "p_draw": raw.get("p_draw", fp.p_draw),
            "p_away": raw.get("p_away", fp.p_away), "p_over25": fp.p_over25, "p_btts": fp.p_btts}
        forward_rows.append({"match_id": fp.match_id, **values})
    forward = pd.DataFrame(forward_rows, columns=["match_id", *PROB_COLUMNS]).assign(source="forward")
    forward = forward[~forward["match_id"].isin(backtest["match_id"])]
    return pd.concat([backtest, forward], ignore_index=True)


async def build_all_features(session) -> pd.DataFrame:
    """Every match's point-in-time features (all input groups, unblanked): what the facets read."""
    from backend.collector.fdorg_matches import load_europe
    from backend.models.chances import load_rated_matches
    from backend.models.data import (
        load_injuries,
        load_lineups,
        load_news_mentions,
        load_news_players,
        load_team_stats,
    )
    from backend.models.features import build_features

    matches = await load_rated_matches(session)
    lineups, goal_events = await load_lineups(session)
    news, news_players = await load_news_mentions(session), await load_news_players(session)
    team_stats, injuries, europe = await load_team_stats(session), await load_injuries(session), await load_europe(session)
    from backend.models.extra_inputs import load_extra_inputs

    extra_inputs = await load_extra_inputs(session)  # as training and the live pipeline do (code review M12)
    return await asyncio.to_thread(build_features, matches, lineups, goal_events, news, team_stats, injuries,
                                   news_players, europe, extra_inputs)


# ----------------------------------------------------------------------------- feature search

async def live_feature_groups(session) -> dict[str, bool]:
    run = (await session.execute(select(TrainingRun).where(TrainingRun.status == "finished")
                                 .order_by(TrainingRun.id.desc()).limit(1))).scalar_one_or_none()
    return dict((run.args or {}).get("feature_groups") or {}) if run else {}


def propose(findings: list, groups_on: dict[str, bool]) -> list[dict[str, Any]]:
    """Input groups that confirmed patterns point to but the live models don't use yet."""
    from backend.models.features import FEATURE_GROUPS

    owner = {col: group for group, cols in FEATURE_GROUPS.items() for col in cols}
    out: dict[str, dict[str, Any]] = {}
    for f in findings:
        if not f.confirmed:
            continue
        for col in f.columns:
            group = owner.get(col)
            if group and not groups_on.get(group):
                entry = out.setdefault(group, {"group": group, "patterns": [], "columns": []})
                entry["patterns"].append(f.key)
                if col not in entry["columns"]:
                    entry["columns"].append(col)
    return list(out.values())


async def proposal_outcomes(session, proposals: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Each proposed group with when it was first proposed and, once a training run has finished since,
    what that run's auto-selection said about it (kept or not, and the log loss change)."""
    row = await session.get(AppSetting, PROPOSALS_KEY)
    before = {p["group"]: p for p in ((row.value or {}).get("proposals", []) if row and isinstance(row.value, dict) else [])}
    run = (await session.execute(select(TrainingRun).where(TrainingRun.status == "finished")
                                 .order_by(TrainingRun.id.desc()).limit(1))).scalar_one_or_none()
    tested = ((run.results or {}).get("feature_selection") or {}).get("groups", {}) if run else {}
    out = []
    for p in proposals:
        first = before.get(p["group"], {}).get("first_proposed_at") or now.isoformat()
        fresh = bool(run and run.finished_at and run.finished_at.isoformat() >= first and p["group"] in tested)
        out.append({**p, "first_proposed_at": first, "tested_in_run": run.id if fresh else None,
                    "result": tested.get(p["group"]) if fresh else None})
    return out


async def proposed_groups() -> set[str]:
    """Groups a confirmed pattern currently points to (read by the training's auto-selection)."""
    from backend.database.engine import AsyncSessionFactory

    async with AsyncSessionFactory() as session:
        row = await session.get(AppSetting, PROPOSALS_KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return {p["group"] for p in value.get("proposals", [])}


# ----------------------------------------------------------------------------- one run

def _set(run_id: int, **values: Any) -> None:
    from backend.scraping.db import engine

    with engine().begin() as connection:
        connection.execute(update(PatternRun).where(PatternRun.id == run_id).values(**values))


def create_run(trigger: str, training_run_id: int | None = None) -> int:
    from backend.scraping.db import engine

    with engine().begin() as connection:
        return connection.execute(PatternRun.__table__.insert().values(
            status="queued", trigger=trigger, training_run_id=training_run_id, model=target_model(),
        ).returning(PatternRun.id)).scalar_one()


async def _remember(session, run_id: int, findings: list, correctors: dict[str, Any],
                    decision: dict[str, Any], now: datetime) -> dict[str, int]:
    """Upsert every found pattern, store this run's numbers, mark the ones no longer confirmed as faded."""
    in_corrector = {p["key"]: p["weight"] for c in correctors.values() for p in c["patterns"]}
    adopted = {m for m, d in decision.items() if d["adopt"]}
    existing = {p.key: p for p in (await session.execute(select(Pattern))).scalars()}
    seen: set[str] = set()
    for f in findings:
        seen.add(f.key)
        row = existing.get(f.key)
        if row is None:
            row = Pattern(key=f.key, market=f.market, selection=f.selection, labels=f.labels,
                          conditions=[list(c) for c in f.conditions], columns=f.columns, text=f.text(),
                          status="candidate", times_found=0, times_confirmed=0, first_found_run_id=run_id,
                          first_found_at=now)
            session.add(row)
        row.labels, row.conditions, row.columns, row.text = f.labels, [list(c) for c in f.conditions], f.columns, f.text()
        row.times_found += 1
        row.status = "confirmed" if f.confirmed else "candidate"
        if f.confirmed:
            row.times_confirmed += 1
            row.first_confirmed_at = row.first_confirmed_at or now
        row.last_run_id, row.last_seen_at = run_id, now
        row.latest = {"discovery": f.discovery, "confirmation": f.confirmation, "shift": f.shift}
        row.in_corrector = f.key in in_corrector
        row.weight = in_corrector.get(f.key)
        row.acted_on = row.in_corrector and f.market in adopted
        await session.flush()
        session.add(PatternFinding(run_id=run_id, pattern_id=row.id, confirmed=f.confirmed, discovery=f.discovery,
                                   confirmation=f.confirmation, shift=f.shift, weight=in_corrector.get(f.key)))
    faded = 0
    for key, row in existing.items():
        if key in seen:
            continue
        if row.status == "confirmed":
            faded += 1
            row.status = "faded"
        elif row.status == "candidate":
            row.status = "dropped"  # no longer significant on the earlier seasons
        row.in_corrector, row.acted_on, row.weight = False, False, None
    return {"faded": faded}


async def run(run_id: int, feats: pd.DataFrame | None = None, progress=print) -> dict[str, Any]:
    """One pattern run end to end (see the module docstring). Returns the run's summary."""
    from backend.database.engine import AsyncSessionFactory
    from backend.models import patterns as P

    model = target_model()
    _set(run_id, status="running", started_at=datetime.now(UTC), pid=os.getpid(), model=model)
    async with AsyncSessionFactory() as session:
        preds = await load_predictions(session, model)
        if feats is None:
            progress("building point-in-time features for every match")
            feats = await build_all_features(session)
        groups_on = await live_feature_groups(session)
    frame = P.prepare(feats, preds)
    if frame.empty:
        raise ValueError(f"No finished matches with {model} predictions yet: train the models first.")
    progress(f"{len(frame):,} finished matches with an out-of-sample {model} prediction")
    mined = await asyncio.to_thread(P.mine, frame)
    findings = mined["findings"]
    progress(f"{mined['tests']:,} segment tests, {len(findings)} patterns found, "
             f"{sum(f.confirmed for f in findings)} confirmed on later seasons")
    evaluation = await asyncio.to_thread(P.walk_forward, frame, progress)
    decision = P.decide(evaluation)
    inputs = P.confirmed_by_market(findings)
    correctors = {m: await asyncio.to_thread(P.fit_corrector, frame, inputs[m], m) for m in P.MARKETS}
    proposals = propose(findings, groups_on)
    now = datetime.now(UTC)
    summary = {"matches": int(len(frame)), "forward": int((frame.get("source") == "forward").sum()),
               "seasons": sorted(int(s) for s in frame["season"].unique()),
               "discovery_seasons": mined["discovery_seasons"], "confirm_seasons": mined["confirm_seasons"],
               "tests": mined["tests"], "found": len(findings), "confirmed": sum(f.confirmed for f in findings),
               "confirmed_by_market": {m: len(v) for m, v in inputs.items()},
               "adopted": [m for m, d in decision.items() if d["adopt"]]}
    async with AsyncSessionFactory() as session:
        summary.update(await _remember(session, run_id, findings, correctors, decision, now))
        proposals = await proposal_outcomes(session, proposals, now)
        statement = insert(AppSetting).values(key=PROPOSALS_KEY, value={"run_id": run_id, "proposals": proposals})
        await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                              set_={"value": statement.excluded.value}))
        await session.commit()
    message = "; ".join(f"{m}: {'adopted' if d['adopt'] else 'not adopted'} ({d['why']})" for m, d in decision.items())
    _set(run_id, status="finished", finished_at=datetime.now(UTC), summary=summary, evaluation=evaluation,
         decision=decision, correctors=correctors, proposals=proposals, message=message)
    progress(message)
    return summary


def execute(run_id: int) -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def go() -> None:
        from backend.database.engine import dispose_database_engine

        try:
            await run(run_id, progress=lambda m: log.info("%s", m))
        finally:
            await dispose_database_engine()

    try:
        asyncio.run(go())
        log.info("pattern run #%s finished", run_id)
    except Exception as exc:
        log.exception("pattern run #%s failed: %s: %s", run_id, type(exc).__name__, exc)
        _set(run_id, status="failed", finished_at=datetime.now(UTC), message=f"{type(exc).__name__}: {exc}")
        raise


def launch(run_id: int) -> int:
    from backend.core.process import background_flags

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    flags = background_flags()
    if sys.platform == "win32":
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path(run_id), "ab") as log:
        process = subprocess.Popen([sys.executable, "-m", "backend.patterns", "--run-id", str(run_id)],
                                   cwd=PROJECT_ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    _set(run_id, pid=process.pid)
    return process.pid


# ----------------------------------------------------------------------------- live predictions

async def latest_run(session, finished: bool = True) -> PatternRun | None:
    query = select(PatternRun).order_by(PatternRun.id.desc()).limit(1)
    if finished:
        query = query.where(PatternRun.status == "finished")
    return (await session.execute(query)).scalar_one_or_none()


def with_corrected(raw: pd.DataFrame, fixed: pd.DataFrame, adopted: list[str]) -> pd.DataFrame:
    """`raw` live predictions with the corrected chances of the adopted markets written in."""
    live = raw.set_index("match_id")
    update_cols = [c for m in adopted for c in (("p_home", "p_draw", "p_away") if m == "1x2"
                                                else ("p_over25",) if m == "ou25" else ("p_btts",))]
    new = fixed.set_index("match_id")[update_cols].astype("float64")
    # Model chances can arrive as float32 (XGBoost, torch), and pandas 3 refuses float64 values written into float32
    # columns: pattern run #4's error, which kept every adopted corrector out of live bets (code review M1).
    live[update_cols] = live[update_cols].astype("float64")
    live.loc[new.index, update_cols] = new.to_numpy()
    return live.reset_index()


async def apply_live(preds: dict[str, pd.DataFrame], upcoming: pd.DataFrame) -> dict[str, Any]:
    """Run the betting model's live predictions through the latest corrector: markets whose corrector was
    adopted are replaced in `preds` (in place); every market's would-be effect and the patterns that apply
    to each match are recorded for the Live analysis page."""
    from backend.database.engine import AsyncSessionFactory
    from backend.models import patterns as P

    model = target_model()
    raw = preds.get(model)
    if raw is None or raw.empty:
        return {"patterns": "no live predictions"}
    async with AsyncSessionFactory() as session:
        run_row = await latest_run(session)
        if run_row is None or not run_row.correctors:
            return {"patterns": "no pattern run yet"}
        texts = {k: (i, t, s) for k, i, t, s in (await session.execute(
            select(Pattern.key, Pattern.id, Pattern.text, Pattern.status))).all()}
    adopted = [m for m, d in (run_row.decision or {}).items() if d.get("adopt")]
    frame = P.add_derived(upcoming.drop(columns=[c for c in P.PROB_COLUMNS if c in upcoming])
                          .merge(raw[["match_id", *P.PROB_COLUMNS]], on="match_id", how="inner"))
    if frame.empty:
        return {"patterns": "no upcoming features"}
    fixed = P.corrected_frame(run_row.correctors, frame)
    matched: dict[int, list[dict[str, Any]]] = {}
    for market, params in run_row.correctors.items():
        for row, hits in zip(frame["match_id"], P.matched_patterns(params, frame), strict=True):
            for h in hits:
                pid, text, status = texts.get(h["key"], (None, h["key"], None))
                matched.setdefault(int(row), []).append({**h, "id": pid, "text": text, "status": status,
                                                         "market": market, "applied": market in adopted})
    record = {"at": datetime.now(UTC).isoformat(), "run_id": run_row.id, "model": model, "adopted": adopted,
              "matches": {}}
    for i, match_id in enumerate(frame["match_id"]):
        record["matches"][str(int(match_id))] = {
            "raw": {c: float(frame[c].iloc[i]) for c in P.PROB_COLUMNS},
            "corrected": {c: float(fixed[c].iloc[i]) for c in P.PROB_COLUMNS},
            "patterns": matched.get(int(match_id), []),
        }
    if adopted:
        preds[model] = with_corrected(raw, fixed, adopted)
    async with AsyncSessionFactory() as session:
        statement = insert(AppSetting).values(key=LIVE_KEY, value=record)
        await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                              set_={"value": statement.excluded.value}))
        await session.commit()
    return {"patterns": f"run #{run_row.id}: adopted {', '.join(adopted) or 'none'}", "matches": len(record["matches"])}


async def live_record(session) -> dict[str, Any]:
    row = await session.get(AppSetting, LIVE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


# ----------------------------------------------------------------------------- automation

async def cycle() -> dict[str, Any]:
    """Re-mine when the last run is older than patterns.remine_every_days, or once
    patterns.remine_after_new_results forward-test matches have settled since it. Never while a training
    run is going (it mines at its end) or another pattern run is."""
    from backend.database.engine import AsyncSessionFactory
    from backend.training import ACTIVE as TRAINING_ACTIVE

    if not cfg("patterns.enabled"):
        return {"patterns": "off"}
    async with AsyncSessionFactory() as session:
        current = await latest_run(session, finished=False)
        if current is not None and current.status in ACTIVE:
            from backend.core.process import kill_run
            from backend.scraping.run import pid_alive

            started = current.started_at or current.created_at
            gone = current.status == "running" and not await asyncio.to_thread(pid_alive, current.pid,
                                                                               current.started_at)
            if not gone and datetime.now(UTC) - started < timedelta(hours=cfg("patterns.stale_hours")):
                return {"patterns": f"run #{current.id} in progress"}
            if not gone:  # hung: stop it, so it can't keep writing Pattern.key next to its replacement (L10)
                await asyncio.to_thread(kill_run, current.pid, current.started_at)
            current.status, current.message = "failed", ("The pattern process stopped (app restart or crash)" if gone
                                                          else "Stopped responding (stopped by the automation loop)")
            current.finished_at = datetime.now(UTC)
            await session.commit()
        # Failed runs in a row wait before the next try, doubling each time (code review L10: a failing run used to be
        # relaunched, as a heavy process, every 15 minutes).
        from backend.automation import retry_wait

        recent = (await session.execute(select(PatternRun).order_by(PatternRun.id.desc())
                                        .limit(cfg("patterns.history_runs")))).scalars().all()
        wait = retry_wait(list(recent), cfg("patterns.remine_every_days"), "patterns.retry_after_failed_minutes")
        if wait is not None:
            return {"patterns": f"run #{recent[0].id} failed; trying again after {wait:%Y-%m-%d %H:%M} UTC"}
        training = (await session.execute(select(func.count()).select_from(TrainingRun)
                                          .where(TrainingRun.status.in_(TRAINING_ACTIVE)))).scalar_one()
        if training:
            return {"patterns": "waiting for the training run (it mines patterns at its end)"}
        if (await session.execute(select(func.count()).select_from(ModelRun).where(
                ModelRun.model == target_model(), ModelRun.kind == "backtest"))).scalar_one() == 0:
            return {"patterns": "no backtest of the betting model yet"}
        last = await latest_run(session)
        reason = "first run"
        if last is not None:
            since = last.finished_at or last.created_at
            new = (await session.execute(select(func.count()).select_from(ForwardPrediction).where(
                ForwardPrediction.model == target_model(), ForwardPrediction.settled_at > since))).scalar_one()
            due = datetime.now(UTC) - since >= timedelta(days=cfg("patterns.remine_every_days"))
            if not due and new < cfg("patterns.remine_after_new_results"):
                return {"patterns": f"next by {(since + timedelta(days=cfg('patterns.remine_every_days'))).date()}"
                                    f" ({new} new results since run #{last.id})"}
            reason = f"{new} new results since run #{last.id}" if not due else "daily re-mine"
    run_id = await asyncio.to_thread(create_run, "automation")
    await asyncio.to_thread(launch, run_id)
    return {"patterns": f"started pattern run #{run_id} ({reason})"}


async def finished_since(when: datetime | None) -> bool:
    """A pattern run finished after `when` (the automation loop then refreshes live predictions)."""
    from backend.database.engine import AsyncSessionFactory

    if when is None:
        return False
    async with AsyncSessionFactory() as session:
        return bool((await session.execute(select(func.count()).select_from(PatternRun).where(
            PatternRun.status == "finished", PatternRun.finished_at > when))).scalar_one())


def main() -> None:
    parser = argparse.ArgumentParser(description="Find patterns in the betting model's mistakes and test the corrector")
    parser.add_argument("--run-id", type=int, help="run a job created by the API / automation loop")
    args = parser.parse_args()
    run_id = args.run_id or create_run("manual")
    from backend.core import eventlog

    eventlog.setup("patterns", process=f"patterns#{run_id}", console="info", run_id=run_id)
    log.info("pattern run #%s started (pid %s)", run_id, os.getpid())
    execute(run_id)


if __name__ == "__main__":
    main()
