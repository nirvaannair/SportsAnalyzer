"""Keep the ESPN scraper running all the time (switch on the Scraper page; on by default).

Called by the automation loop every 15 minutes:
  * history backfill, NEWEST FIRST, in three chunks: the last 2 years, then mid-2021 to two
    years ago, then mid-2019 to mid-2021. Each chunk is resumed until it finishes (pages
    already fetched come from the cache, so a restart costs almost nothing);
  * otherwise, every 6 hours, scrape the last 10 days (new results, lineups) and the next 14
    (fixtures).
Only one scrape runs at a time; rate limits are waited out inside the crawl
(backend/scraping/middleware.py).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting, ScrapeRun
from backend.scraping import run as runner

SETTING_KEY = "scraper_auto"
_last_load: dict[str, datetime] = {}
ACTIVE = ("queued", "running", "loading")


async def get_auto(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, SETTING_KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return {"enabled": bool(value.get("enabled", True)), "last_action": value.get("last_action")}


async def status(session: AsyncSession) -> dict[str, Any]:
    """The switch, the last thing the automatic scraper did, and whether each job is on schedule."""
    auto = await get_auto(session)
    runs = list((await session.execute(select(ScrapeRun).order_by(ScrapeRun.id.desc())
                                       .limit(cfg("scraper.health_runs")))).scalars())
    return {**auto, "health": health(runs, auto["enabled"], feeds=await feed_last_items(session))}


async def feed_last_items(session: AsyncSession) -> dict[str, datetime | None]:
    """Each RSS feed in settings -> when its newest stored story was published (None: none ever)."""
    from sqlalchemy import func

    from backend.database.models import NewsArticle

    names = [feed["name"] for feed in cfg("news.rss")]
    newest = dict((await session.execute(
        select(NewsArticle.provider, func.max(NewsArticle.published_at))
        .where(NewsArticle.provider.in_(names)).group_by(NewsArticle.provider))).all())
    return {name: newest.get(name) for name in names}


def silent_feeds(feeds: dict[str, datetime | None], now: datetime) -> list[dict[str, Any]]:
    """RSS feeds with no new story for news.feed_silent_days (code review D9): a feed that died (HTTP 405, moved,
    stopped updating) used to go unnoticed among the others."""
    labels = {feed["name"]: feed.get("label", feed["name"]) for feed in cfg("news.rss")}
    limit = timedelta(days=cfg("news.feed_silent_days"))
    return [{"feed": name, "label": labels.get(name, name), "last_item_at": last}
            for name, last in sorted(feeds.items()) if last is None or now - last > limit]


async def set_auto(session: AsyncSession, **values: Any) -> dict[str, Any]:
    current = await get_auto(session)
    current.update(values)
    statement = insert(AppSetting).values(key=SETTING_KEY, value=current)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                          set_={"value": statement.excluded.value}))
    return current


def backfill_chunks(today: date) -> list[tuple[date, date]]:
    """Newest first: the last `newest_first_years`, then `chunk_years` at a time back to `history_start`."""
    start = date.fromisoformat(cfg("scraper.history_start"))
    edge = max(start, today - timedelta(days=round(365.25 * cfg("scraper.newest_first_years"))))
    chunks = [(edge, today)]
    while edge > start:
        older = max(start, edge - timedelta(days=round(365.25 * cfg("scraper.chunk_years"))))
        chunks.append((older, edge))
        edge = older
    return chunks


def _covers(run: ScrapeRun, start: date, end: date) -> bool:
    args = run.args or {}
    if args.get("leagues"):
        return False
    try:
        covered_from, covered_to = date.fromisoformat(args["date_from"]), date.fromisoformat(args["date_to"])
        return covered_from <= start and covered_to >= end - timedelta(days=cfg("scraper.cover_slack_days"))
    except (KeyError, ValueError):
        return False


def _is_backfill(run: ScrapeRun) -> bool:
    args = run.args or {}
    try:
        span = date.fromisoformat(args["date_to"]) - date.fromisoformat(args["date_from"])
        return not args.get("leagues") and span > timedelta(days=cfg("scraper.backfill_min_span_days"))
    except (KeyError, ValueError):
        return False


async def _start(date_from: date, date_to: date) -> int:
    args = {"leagues": "", "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "refetch": ""}
    return await _launch("espn_matches", args)


async def _launch(spider: str, args: dict[str, str]) -> int:
    run_id = await asyncio.to_thread(runner.create_run, spider, args)
    await asyncio.to_thread(runner.launch, run_id)
    return run_id


def _refused(run: ScrapeRun) -> int:
    """Pages a site refused or that no longer exist (HTTP 4xx) in one run; redirects don't count."""
    errors = (run.stats or {}).get("http_errors") or {}
    return sum(int(n) for code, n in errors.items() if str(code).startswith("4"))


def health(runs: list[ScrapeRun], enabled: bool, now: datetime | None = None,
           feeds: dict[str, datetime | None] | None = None) -> dict[str, Any]:
    """Is the scraper really working? One line per automatic job (newest run first in `runs`):
    ok = its latest run finished and the next one isn't overdue; late = overdue by more than
    scraper.health_grace_minutes (the automation loop starts jobs every 15 minutes); failed = its latest
    run failed; running = a run is going now."""
    now = now or datetime.now(UTC)
    grace = timedelta(minutes=cfg("scraper.health_grace_minutes"))
    jobs = [("recent", "Recent results & upcoming matches (ESPN)",
             [r for r in runs if r.spider == "espn_matches" and not _is_backfill(r)],
             timedelta(hours=cfg("scraper.recent_every_hours")))]
    labels = {"espn_news": "ESPN news", "rss_news": "News feeds (RSS)"}
    jobs += [(spider, labels.get(spider, spider), [r for r in runs if r.spider == spider],
              timedelta(minutes=cfg("news.every_minutes"))) for spider in cfg("news.spiders")]
    out = []
    for key, label, job_runs, every in jobs:
        last = job_runs[0] if job_runs else None
        line = {"job": key, "label": label, "every_minutes": round(every.total_seconds() / 60),
                "last_at": last.created_at if last else None, "status": last.status if last else None,
                "items": (last.stats or {}).get("items") if last else None, "refused": _refused(last) if last else 0}
        if not enabled:
            line.update(state="off", text="Automatic scraping is off")
        elif last is None:
            line.update(state="late", text="Never run yet")
        elif last.status in ACTIVE:
            line.update(state="running", text=f"Running now (run #{last.id})")
        elif last.status == "failed":
            line.update(state="failed", text=f"Last run #{last.id} failed: {last.message or 'see its log'}")
        elif now - last.created_at > every + grace:
            line.update(state="late", text=f"Overdue: due every {_span(every)}, last run {_span(now - last.created_at)} ago")
        else:
            refused = f"; {line['refused']} pages refused by their sites" if line["refused"] else ""
            line.update(state="ok", text=f"OK: run #{last.id} {_span(now - last.created_at)} ago, "
                                         f"{line['items'] or 0:,} items{refused}")
        if key == "rss_news" and feeds is not None:
            silent = silent_feeds(feeds, now)
            line["silent_feeds"] = silent
            if silent and enabled:
                line["text"] += (f"; {len(silent)} of {len(feeds)} feeds silent for over "
                                 f"{cfg('news.feed_silent_days')} days: " + ", ".join(f["label"] for f in silent))
        out.append(line)
    states = {line["state"] for line in out}
    overall = "off" if not enabled else "failed" if "failed" in states else "late" if "late" in states else "ok"
    return {"state": overall, "jobs": out}


def _span(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} h"


def hung(run: ScrapeRun, now: datetime | None = None) -> str | None:
    """Why a running crawl counts as hung, or None: longer than scraper.max_hours for its spider, or no heartbeat
    (the live counters, written every few seconds while it crawls) for scraper.heartbeat_stale_minutes."""
    if run.status not in ("running", "loading") or run.started_at is None:
        return None
    now = now or datetime.now(UTC)
    limits = cfg("scraper.max_hours")
    hours = float(limits.get(run.spider, limits["default"]))
    if now - run.started_at > timedelta(hours=hours):
        return f"Still {run.status} after {hours:g} h; stopped by the automation loop."
    stale = timedelta(minutes=cfg("scraper.heartbeat_stale_minutes"))
    beat = (run.stats or {}).get("beat_at")
    last = datetime.fromisoformat(beat) if beat else run.started_at
    if run.status == "running" and now - last > stale:
        return f"No sign of life for {stale.total_seconds() / 60:g} min while crawling; stopped by the automation loop."
    return None


async def cycle(session: AsyncSession, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    auto = await get_auto(session)
    if not auto["enabled"]:
        return {"scraper": "auto off"}

    runs = (await session.execute(select(ScrapeRun).order_by(ScrapeRun.id.desc())
                                  .limit(cfg("scraper.health_runs")))).scalars().all()
    for run in runs:  # a process that died without reporting back
        if run.status in ACTIVE and not await asyncio.to_thread(runner.pid_alive, run.pid, run.started_at):
            run.status, run.finished_at = "failed", datetime.now(UTC)
            run.message = run.message or "The scraper process ended unexpectedly (see log)."
        elif (problem := hung(run)) is not None:  # code review L4: a hung crawl no longer blocks the next one
            from backend.core.process import kill_run

            await asyncio.to_thread(kill_run, run.pid, run.started_at)
            run.status, run.finished_at, run.message = "failed", datetime.now(UTC), problem
    report: dict[str, Any] = {}
    # News is quick (10 requests) and runs alongside the match scraper, once an hour.
    for spider in cfg("news.spiders"):
        news = [r for r in runs if r.spider == spider]
        due = not news or datetime.now(UTC) - news[0].created_at >= timedelta(minutes=cfg("news.every_minutes"))
        if due and not any(r.status in ACTIVE for r in news):
            report[spider] = f"run #{await _launch(spider, {})}"

    matches_runs = [r for r in runs if r.spider == "espn_matches"]
    active = [r for r in matches_runs if r.status in ACTIVE]
    if any(r.status == "running" for r in active):
        last = _last_load.get("espn")
        if last is None or datetime.now(UTC) - last >= timedelta(minutes=cfg("scraper.load_every_minutes")):
            from backend.scraping.loaders import load_espn

            _last_load["espn"] = datetime.now(UTC)
            loaded = await load_espn(session)
            report["loaded_while_running"] = {k: v for k, v in loaded.items() if k in ("loaded", "waiting_for_links", "skipped")}

    actions = []
    # 1. Recent results and upcoming fixtures come first and run alongside the history backfill:
    #    bets, mock bets and the models' corrections all wait on yesterday's scores.
    recent = [r for r in matches_runs if not _is_backfill(r)]
    if not any(r.status in ACTIVE for r in recent):
        last_recent = max((r.created_at for r in recent), default=None)
        if last_recent is None or datetime.now(UTC) - last_recent >= timedelta(hours=cfg("scraper.recent_every_hours")):
            run_id = await _start(today - timedelta(days=cfg("scraper.recent_days_back")),
                                  today + timedelta(days=cfg("scraper.recent_days_ahead")))
            actions.append(f"run #{run_id}: recent results and upcoming matches")
    else:
        actions.append(f"run #{next(r.id for r in recent if r.status in ACTIVE)}: recent results")
    # 2. History backfill, newest first, one chunk at a time.
    backfill = [r for r in active if _is_backfill(r)]
    if backfill:
        actions.append(f"run #{backfill[0].id}: history backfill {backfill[0].status}")
    else:
        finished = [r for r in matches_runs if r.status == "finished"]
        todo = [(a, b) for a, b in backfill_chunks(today) if not any(_covers(r, a, b) for r in finished)]
        if todo:
            start, end = todo[0]
            run_id = await _start(start, end)
            actions.append(f"run #{run_id}: history backfill {start} to {end} (newest first)")
    action = "; ".join(actions) or "up to date"
    await set_auto(session, last_action={"at": datetime.now(UTC).isoformat(), "action": action})
    return {**report, "scraper": action}
