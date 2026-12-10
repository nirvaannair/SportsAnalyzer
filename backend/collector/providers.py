"""The free API providers the background collector uses and what to fetch from each.

Everything about a provider (address, free-plan limits, budgets, seasons, league IDs, key
names) comes from config/settings.toml under [collector.providers.*] and [[leagues]];
this module only knows HOW to turn those settings into a queue of requests.
Odds endpoints are never requested for data: the models must not learn from bookmaker odds. The one
exception is a provider marked `price_source` in settings (The Odds API): its prices go to odds_quotes as
payouts and reference prices only, never into a model (backend/collector/odds_api.py).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from backend.core.settings import cfg


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    endpoint: str
    params: dict[str, Any]
    label: str
    priority: int


def _season_start(today: date | None = None) -> int:
    """European seasons start in July/August: Nov 2026 -> 2026, Mar 2027 -> 2026."""
    today = today or date.today()
    return today.year if today.month >= 7 else today.year - 1


def _season_label(season: int) -> str:
    return f"{season}/{(season + 1) % 100:02d}"


@dataclass(frozen=True)
class Provider:
    name: str
    planner: Callable[[], list[TaskSpec]]

    @property
    def settings(self) -> dict[str, Any]:
        return cfg(f"collector.providers.{self.name}")

    def __getattr__(self, item: str) -> Any:  # label, base_url, plan, min_interval_seconds, ...
        try:
            return self.settings[item]
        except KeyError:
            if item in ("key_env", "key_header", "signup_url", "plan_daily_limit"):
                return None
            raise AttributeError(item) from None

    @property
    def min_interval_s(self) -> float:
        return float(self.settings["min_interval_seconds"])

    def key(self) -> str | None:
        if self.key_env:
            return os.getenv(self.key_env)
        optional = self.settings.get("key_env_optional")
        return (os.getenv(optional) if optional else None) or self.settings.get("default_key")

    def configured(self) -> bool:
        return self.key_env is None or bool((self.key() or "").strip())

    def headers(self) -> dict[str, str]:
        """The key header (with the provider's key_prefix, e.g. Bzzoiro's "Token "): sent, never stored."""
        if self.key_header and self.key():
            return {self.key_header: f"{self.settings.get('key_prefix') or ''}{(self.key() or '').strip()}"}
        return {}


# --- planners: which requests each provider should get -------------------------------------------

def api_football_seasons(today: date | None = None) -> list[int]:
    """Seasons to collect, newest first: from first_season in settings up to the current one."""
    first = int(cfg("collector.providers.api_football.first_season"))
    return list(range(_season_start(today), first - 1, -1))


def season_priority(base: int, season: int, newest: int) -> int:
    """Lower runs first. Everything about a season runs before the next older season starts; seasons past
    core_seasons only after everything else (owner: 2026, then 2025, then 2024, then the rest)."""
    settings = cfg("collector.providers.api_football")
    rank = max(0, newest - season)
    later = settings["older_seasons_after"] if rank >= settings["core_seasons"] else 0
    return int(base + rank * settings["season_priority_step"] + later)


def season_kind(kind: str, current: bool) -> str:
    """The current season changes every matchday: its tasks get their own kind, fetched again (refresh rules)."""
    return f"{CURRENT_PREFIX}{kind}" if current else kind


CURRENT_PREFIX = "current_"


def refresh_rules(provider: str) -> dict[str, float]:
    """Kind -> days after which a done task is fetched again: the provider's refresh_days, plus the current-season
    kind of every API-Football league-season and club-season endpoint that sets its own refresh_days."""
    settings = cfg(f"collector.providers.{provider}", {})
    rules = {kind: float(days) for kind, days in (settings.get("refresh_days") or {}).items()}
    specs = [*(settings.get("season_endpoints") or []), *([settings["team_season"]] if "team_season" in settings else [])]
    for spec in specs:
        if spec.get("refresh_days") is not None:
            rules[season_kind(spec["kind"], True)] = float(spec["refresh_days"])
    return rules


def _api_football_tasks() -> list[TaskSpec]:
    """Only the leagues we bet on ([[leagues]]): what API-Football holds for each (coverage), then per season
    the fixture and injury lists and every other league-season endpoint (season_endpoints: clubs and venues,
    rounds, standings, player season stats page 1, top scorers...). Requests for seasons without coverage are
    skipped once the coverage answer is in (engine.apply_coverage)."""
    settings = cfg("collector.providers.api_football")
    coverage, lists = settings["coverage"], settings["lists"]
    tasks = [TaskSpec(coverage["kind"], coverage["endpoint"], {"id": lg["api_football"]},
                      f"{coverage['label']} {lg['name']}", coverage["priority"]) for lg in cfg("leagues")]
    seasons = api_football_seasons()
    for season in seasons:
        current = season == seasons[0]
        for lg in cfg("leagues"):
            p = {"league": lg["api_football"], "season": season}
            label = f"{lg['name']} {_season_label(season)}"
            tasks.append(TaskSpec(season_kind("injuries", current), "injuries", p,
                                  f"Injuries {label}", season_priority(lists["injuries"], season, seasons[0])))
            tasks.append(TaskSpec(season_kind("fixtures", current), "fixtures", p,
                                  f"Fixtures {label}", season_priority(lists["fixtures"], season, seasons[0])))
            for spec in settings.get("season_endpoints") or []:
                params = {**p, "page": 1} if spec.get("paged") else p
                tasks.append(TaskSpec(season_kind(spec["kind"], current), spec["endpoint"], params,
                                      f"{spec['label']} {label}" + (" (page 1)" if spec.get("paged") else ""),
                                      season_priority(spec["priority"], season, seasons[0])))
    # Match details, further pages, club-season stats and per-club requests are added by engine.expand_followups()
    # once the fixture lists (and page 1) are in.
    return tasks


def _football_data_tasks() -> list[TaskSpec]:
    settings = cfg("collector.providers.football_data_org")
    competitions = {lg["football_data_org"]: lg["name"] for lg in cfg("leagues") if lg.get("football_data_org")}
    competitions.update(settings.get("extra_competitions", {}))
    current = _season_start()
    tasks = []
    for code, name in competitions.items():
        tasks.append(TaskSpec("teams", f"v4/competitions/{code}/teams", {"season": current},
                              f"Squads {name} {_season_label(current)}", 10))
        for season in range(current, current - settings["seasons_back"], -1):
            # The current season changes every matchday (scores, kickoff times): its own kind, refreshed often.
            kind = "current_matches" if season == current else "matches"
            tasks.append(TaskSpec(kind, f"v4/competitions/{code}/matches", {"season": season},
                                  f"Matches {name} {_season_label(season)}", 20 if season == current else 30))
    return tasks


def _openligadb_tasks() -> list[TaskSpec]:
    shortcuts = cfg("collector.providers.openligadb.league_shortcuts")
    names = {lg["code"]: lg["name"] for lg in cfg("leagues")}
    first = date.fromisoformat(cfg("scraper.history_start")).year
    tasks = []
    for code, shortcut in shortcuts.items():
        for season in range(_season_start(), first - 1, -1):
            tasks.append(TaskSpec("matches", f"getmatchdata/{shortcut}/{season}", {},
                                  f"Matches {names.get(code, code)} {_season_label(season)}", 20))
    return tasks


def _thesportsdb_tasks() -> list[TaskSpec]:
    return [TaskSpec("teams", "lookup_all_teams.php", {"id": lg["thesportsdb"]}, f"Teams {lg['name']}", 10)
            for lg in cfg("leagues") if lg.get("thesportsdb")]


def _clubelo_tasks() -> list[TaskSpec]:
    """Today's ratings of every club (one request a day); club histories are queued after it is stored."""
    from backend.collector.clubelo import snapshot_task_date

    snapshot = cfg("collector.providers.clubelo.snapshot")
    day = snapshot_task_date()
    return [TaskSpec(snapshot["kind"], day, {}, f"{snapshot['label']} {day}", snapshot["priority"])]


def _odds_api_tasks() -> list[TaskSpec]:
    """Each league's upcoming matches (free). Price requests are queued by odds_api.plan_due, by kickoff."""
    from backend.collector import odds_api

    events = odds_api.settings()["events"]
    names = {lg["code"]: lg["name"] for lg in cfg("leagues")}
    return [TaskSpec(events["kind"], odds_api.events_endpoint(sport), {}, f"{events['label']}: {names[code]}",
                     events["priority"]) for code, sport in odds_api.sport_keys().items()]


_PLANNERS: dict[str, Callable[[], list[TaskSpec]]] = {
    "api_football": _api_football_tasks,
    "football_data_org": _football_data_tasks,
    "openligadb": _openligadb_tasks,
    "thesportsdb": _thesportsdb_tasks,
    "clubelo": _clubelo_tasks,
    "odds_api": _odds_api_tasks,
}
def _bzzoiro_tasks() -> list[TaskSpec]:
    """Each league's seasons (refreshed weekly). Pages of finished matches, then each match's stats, are queued from
    the answers (backend/collector/bzzoiro.py)."""
    from backend.collector import bzzoiro

    seasons = bzzoiro.settings()["seasons"]
    return [TaskSpec(seasons["kind"], bzzoiro.seasons_endpoint(league_id), {}, f"{seasons['label']} {lg['name']}",
                     seasons["priority"]) for league_id, lg in bzzoiro.leagues().items()]


_PLANNERS["bzzoiro"] = _bzzoiro_tasks
# Only providers that are configured in settings are used.
PROVIDERS: dict[str, Provider] = {name: Provider(name, planner) for name, planner in _PLANNERS.items()
                                  if name in cfg("collector.providers")}


def is_price_source(provider: str | None) -> bool:
    """Providers whose whole job is prices (settings `price_source`): stored as prices, never model inputs."""
    return bool(provider and cfg(f"collector.providers.{provider}", {}).get("price_source"))


def is_stored_only(endpoint: str, provider: str | None) -> bool:
    """Endpoints a provider may collect although a forbidden word is in their name (settings
    `stored_only_endpoints`: API-Football's own predictions): kept in the raw store only, never parsed, never a model
    input. Exact endpoint names only."""
    return bool(provider) and endpoint in (cfg(f"collector.providers.{provider}", {}).get("stored_only_endpoints") or [])


def check_endpoint(endpoint: str, provider: str | None = None) -> None:
    """The collector never asks a data provider for odds (only a price-source provider may)."""
    lowered = endpoint.lower()
    if is_price_source(provider) or is_stored_only(endpoint, provider):
        return
    if any(word in lowered for word in cfg("collector.forbidden_endpoint_words")):
        raise ValueError(f"Collector refuses odds endpoint {endpoint!r}")
