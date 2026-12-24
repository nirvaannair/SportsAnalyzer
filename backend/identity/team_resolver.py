"""Match other providers' teams to canonical teams.

Two kinds of evidence:

1. Fixture evidence (strong). A provider team that played on the same dates, at the
   same venue side, with the same scores as one canonical team *is* that team, however
   differently it is spelled ("Manchester United" vs "Man United", "Borussia
   Mönchengladbach" vs "M'gladbach").
2. Name similarity (weak). Used to rank candidates for manual review, and to decide
   alone only on an exact normalized-name match within the same country.

Anything not decided confidently stays `unresolved` and appears on the dashboard's
Identity review page.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import Competition, Match, ProviderEntityMapping, Team
from backend.identity.mappings import MappingStatus, ResolutionMethod
from backend.identity.normalization import EntityNameNormalizer


@lru_cache(maxsize=4)
def _normalizer(words: tuple[str, ...]) -> EntityNameNormalizer:
    """Club names without the words that carry no identity (identity.name_noise_words)."""
    return EntityNameNormalizer(remove_tokens=list(words))


@lru_cache(maxsize=20_000)
def _normalized(name: str, words: tuple[str, ...]) -> str:
    try:
        return _normalizer(words).normalize(name).normalized
    except ValueError:
        return name.casefold().strip()


def normalize(name: str) -> str:
    return _normalized(name, tuple(cfg("identity.name_noise_words")))


def name_similarity(a: str, b: str) -> float:
    """0..1. Combines character similarity with abbreviation-aware token overlap."""
    return _similarity(normalize(a), normalize(b))


@lru_cache(maxsize=200_000)
def _similarity(na: str, nb: str) -> float:
    if na == nb:
        return 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    ta, tb = na.split(), nb.split()
    # "man" matches "manchester", "ath" matches "athletic": count prefix hits
    hits = sum(1 for x in ta if any(y.startswith(x) or x.startswith(y) for y in tb))
    overlap = hits / max(len(ta), len(tb))
    return max(ratio, 0.5 * ratio + 0.5 * overlap)


async def club_names(session: AsyncSession) -> dict[int, frozenset[str]]:
    """Team id -> every name used for that club: ours, and each provider's whose link to it is active (made by shared
    results, or on Identity review). Our short names alone hide clubs from a source that writes them out: Stake's
    "Queens Park Rangers", "Olympique Lyonnais" and "Real Sociedad San Sebastian" were never linked to QPR, Lyon and
    Sociedad, so no match of theirs could be bet (until 2026-12-24)."""
    names = {team_id: {name} for team_id, name in (await session.execute(select(Team.id, Team.name))).all()}
    for team_id, label in (await session.execute(select(
            ProviderEntityMapping.canonical_id, ProviderEntityMapping.provider_label).where(
            ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.status == MappingStatus.ACTIVE.value))).all():
        if team_id in names:
            names[team_id].add(label)
    return {team_id: frozenset(known) for team_id, known in names.items()}


def club_similarity(name: str | None, known: Collection[str]) -> float:
    """How well a provider's club name fits the closest of the names we know for a club (0..1)."""
    return _club_similarity(name or "", frozenset(known), tuple(cfg("identity.name_noise_words")))


@lru_cache(maxsize=50_000)  # the bet slips page asks this for every price of every match, each time the same
def _club_similarity(name: str, known: frozenset[str], words: tuple[str, ...]) -> float:
    return max((_similarity(_normalized(name, words), _normalized(k, words)) for k in known), default=0.0)


def is_club(name: str | None, team_id: int, clubs: Mapping[int, Collection[str]], minimum: float) -> bool:
    """Whether a provider's club name means this club: it fits one of its names at least this well, and no other of
    `clubs` (the league's clubs) as well. A minimum alone lets a similar neighbour through ("Swansea City" for
    Cardiff's opponent, "Real Betis" for Real Madrid): on 456 Stake matches it accepted 19 wrong games and 19 with the
    sides swapped, while this rule accepted every right one and none of those (2026-12-24)."""
    own = club_similarity(name, clubs[team_id])
    return own >= minimum and all(club_similarity(name, known) < own for other, known in clubs.items() if other != team_id)


@dataclass
class Candidate:
    team_id: int
    name: str
    fixture_score: float | None
    name_score: float

    def as_json(self) -> dict[str, Any]:
        return {
            "team_id": self.team_id,
            "name": self.name,
            "fixture_score": None if self.fixture_score is None else round(self.fixture_score, 3),
            "name_score": round(self.name_score, 3),
        }


async def _canonical_matches(session: AsyncSession, country: str, dates: set[date]) -> dict:
    """{(date, home_goals, away_goals): [(home_team_id, away_team_id), ...]} for the dates needed."""
    window = {d + timedelta(days=k) for d in dates for k in (-1, 0, 1)}
    rows = await session.execute(
        select(Match.match_date, Match.home_goals, Match.away_goals, Match.home_team_id, Match.away_team_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(and_(Competition.country == country, Match.match_date.in_(window), Match.status == "finished"))
    )
    index: dict[tuple[date, int, int], list[tuple[int, int]]] = defaultdict(list)
    for d, hg, ag, home, away in rows:
        index[(d, hg, ag)].append((home, away))
    return index


def _fixture_votes(evidence: list[dict[str, Any]], index: dict) -> tuple[dict[int, int], int]:
    """Count, per canonical team, how many of the provider team's results it also has."""
    votes: dict[int, int] = defaultdict(int)
    usable = 0
    covered = {key[0] for key in index}  # dates for which we have finished results to compare with
    for f in evidence:
        if f.get("home_goals") is None or f.get("away_goals") is None:
            continue
        d = date.fromisoformat(f["date"])
        # Provider dates are UTC; the local (our) date is the same day or, for late kickoffs, the next.
        if not any(d + timedelta(days=k) in covered for k in (0, 1)):
            continue  # our results for that day aren't in yet: neither for nor against
        usable += 1
        seen: set[int] = set()
        for k in (0, -1, 1):  # kickoff dates can differ by a day across timezones
            for home, away in index.get((d + timedelta(days=k), f["home_goals"], f["away_goals"]), []):
                team = home if f["is_home"] else away
                if team not in seen:
                    seen.add(team)
                    votes[team] += 1
    return votes, usable


async def resolve_mapping(session: AsyncSession, mapping: ProviderEntityMapping,
                          teams_in_country: list[Team], taken: set[int]) -> bool:
    """Try to resolve one unresolved team mapping in place. Returns True if resolved."""
    evidence = [f for season in mapping.context.get("fixtures", {}).values() for f in season]
    dates = {date.fromisoformat(f["date"]) for f in evidence}
    index = await _canonical_matches(session, mapping.context.get("country", ""), dates) if dates else {}
    votes, usable = _fixture_votes(evidence, index)

    candidates = [
        Candidate(
            team_id=t.id,
            name=t.name,
            fixture_score=(votes.get(t.id, 0) / usable) if usable else None,
            name_score=name_similarity(mapping.provider_label, t.name),
        )
        for t in teams_in_country
        if t.id not in set(mapping.context.get("not", []))  # links undone on Identity review stay undone
    ]
    candidates.sort(key=lambda c: ((c.fixture_score or 0), c.name_score), reverse=True)
    mapping.candidates = [c.as_json() for c in candidates[:5]]

    best = candidates[0] if candidates else None
    runner_up = candidates[1] if len(candidates) > 1 else None
    decision: tuple[str, float] | None = None
    rules = cfg("identity.rules")
    same, few, close = rules["same_name"], rules["few_results"], rules["close_name"]

    if best and usable >= cfg("identity.min_fixtures") and best.fixture_score is not None:
        second = (runner_up.fixture_score or 0) if runner_up else 0
        if best.fixture_score >= cfg("identity.auto_accept") and second <= cfg("identity.max_runner_up"):
            decision = (ResolutionMethod.COMPOSITE_SCORE.value, best.fixture_score)
    elif best and best.name_score == 1.0 and (not runner_up or runner_up.name_score < same["runner_up_below"]):
        decision = (ResolutionMethod.NAME_AND_CONTEXT.value, same["confidence"])
    elif best and usable >= few["min_results"] and best.fixture_score == 1.0:
        # Few results, but every one of them lines up with this team.
        second = (runner_up.fixture_score or 0) if runner_up else 0
        if usable >= few["clear_min_results"] and second <= few["clear_runner_up_max"]:
            decision = (ResolutionMethod.COMPOSITE_SCORE.value, few["clear_confidence"])
        elif best.name_score >= few["min_name"] and second <= few["runner_up_max"]:
            decision = (ResolutionMethod.COMPOSITE_SCORE.value, few["confidence"])
    elif best and best.name_score >= close["min_name"] and (best.fixture_score is None
                                                           or best.fixture_score >= close["min_results_share"]):
        # Very close name ("Birmingham City" / "Birmingham"), clearly ahead, results don't disagree.
        by_name = sorted((c.name_score for c in candidates), reverse=True)
        if len(by_name) < 2 or by_name[1] <= best.name_score - close["margin"]:
            decision = (ResolutionMethod.NAME_AND_CONTEXT.value, close["confidence"])

    if decision is None or best is None or best.team_id in taken:
        mapping.status = MappingStatus.UNRESOLVED.value
        return False

    mapping.canonical_id = best.team_id
    mapping.status = MappingStatus.ACTIVE.value
    mapping.method, mapping.confidence = decision
    taken.add(best.team_id)
    return True


async def resolve_unresolved_teams(session: AsyncSession) -> dict[str, int]:
    """Run the resolver over every unresolved team mapping, then re-check rejected ones (recheck_rejected_teams)."""
    unresolved = list((await session.execute(
        select(ProviderEntityMapping).where(
            ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.status == MappingStatus.UNRESOLVED.value,
        )
    )).scalars())

    teams_by_country: dict[str, list[Team]] = defaultdict(list)
    for team in (await session.execute(select(Team))).scalars():
        teams_by_country[team.country].append(team)

    # One provider team per canonical team, per provider.
    taken_rows = await session.execute(
        select(ProviderEntityMapping.provider_name, ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.status == MappingStatus.ACTIVE.value,
        )
    )
    taken: dict[str, set[int]] = defaultdict(set)
    for provider, canonical_id in taken_rows:
        taken[provider].add(canonical_id)

    resolved = 0
    for mapping in unresolved:
        country_teams = teams_by_country.get(mapping.context.get("country", ""), [])
        if await resolve_mapping(session, mapping, country_teams, taken[mapping.provider_name]):
            resolved += 1
    relinked = await recheck_rejected_teams(session, taken)
    await session.flush()
    return {"resolved": resolved, "review": len(unresolved) - resolved, "relinked": relinked}


async def recheck_rejected_teams(session: AsyncSession, taken: dict[str, set[int]]) -> int:
    """Link a rejected provider team again when its results clearly say it is one of our clubs.

    A rejection means "not one of ours" (a cup opponent from abroad). Four clubs of our leagues were rejected on
    Identity review before their opponents were linked, when no results could vouch for them, and a rejected link
    was never looked at again: none of their matches was linked to ESPN, so ESPN's results and kick-off times
    (what stays after API-Football Pro, 2027-01-04) never reached them. Only results decide here, never the name:
    at least identity.recheck_rejected_min_results shared results (same day, same score), auto_accept of them on
    one club and at most max_runner_up on any other. A true foreign side shares no results with our leagues."""
    rejected = list((await session.execute(select(ProviderEntityMapping).where(
        ProviderEntityMapping.entity_type == "team",
        ProviderEntityMapping.status == MappingStatus.REJECTED.value))).scalars())
    countries = {lg["country"] for lg in cfg("leagues")}
    relinked = 0
    for mapping in rejected:
        country = (mapping.context or {}).get("country", "")
        evidence = [f for season in (mapping.context or {}).get("fixtures", {}).values() for f in season]
        if country not in countries or not evidence:
            continue
        index = await _canonical_matches(session, country, {date.fromisoformat(f["date"]) for f in evidence})
        votes, usable = _fixture_votes(evidence, index)
        if usable < cfg("identity.recheck_rejected_min_results"):
            continue
        undone = set((mapping.context or {}).get("not", []))
        ranked = sorted(((v / usable, t) for t, v in votes.items() if t not in undone), reverse=True)
        if not ranked:
            continue
        (best, team_id), second = ranked[0], (ranked[1][0] if len(ranked) > 1 else 0.0)
        if best < cfg("identity.auto_accept") or second > cfg("identity.max_runner_up") \
                or team_id in taken[mapping.provider_name]:
            continue
        mapping.canonical_id, mapping.status = team_id, MappingStatus.ACTIVE.value
        mapping.method, mapping.confidence = ResolutionMethod.COMPOSITE_SCORE.value, round(best, 3)
        mapping.context = {**mapping.context, "relinked_from_rejected": {"results": usable, "share": round(best, 3)}}
        taken[mapping.provider_name].add(team_id)
        relinked += 1
    return relinked


async def link_fixtures_to_matches(session: AsyncSession, provider: str = "api_football") -> int:
    """Map a provider's fixtures to canonical matches once both teams are resolved."""
    window = timedelta(days=cfg("identity.link_day_window"))
    team_map = dict((await session.execute(
        select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.provider_name == provider,
            ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.status == MappingStatus.ACTIVE.value,
        )
    )).all())

    fixtures = list((await session.execute(
        select(ProviderEntityMapping).where(
            ProviderEntityMapping.provider_name == provider,
            ProviderEntityMapping.entity_type == "match",
            ProviderEntityMapping.status == MappingStatus.UNRESOLVED.value,
        )
    )).scalars())

    linked = 0
    for fixture in fixtures:
        home, away = team_map.get(fixture.context["home_id"]), team_map.get(fixture.context["away_id"])
        if home is None or away is None:
            continue
        d = date.fromisoformat(fixture.context["date"])
        match_id = (await session.execute(
            select(Match.id).where(
                Match.home_team_id == home, Match.away_team_id == away,
                Match.match_date.between(d - window, d + window),
            )
        )).scalar_one_or_none()
        if match_id is not None:
            fixture.canonical_id = match_id
            fixture.status = MappingStatus.ACTIVE.value
            fixture.method = ResolutionMethod.DETERMINISTIC_RULE.value
            fixture.confidence = 1.0
            linked += 1
    await session.flush()
    return linked
