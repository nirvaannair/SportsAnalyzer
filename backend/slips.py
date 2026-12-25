"""Bet slips page: how every strategy builds its slip right now, and why each match was (or wasn't) picked.

Nothing is re-implemented here: each strategy's slip comes from the autopilot's own `plan()` (backend/
strategies/engine.py), run with a trace that records what became of every selection (already bet, no
usable price, or the strategy rules it failed). This module only counts and explains:

  1. the Stake funnel: the fixtures the helper captured -> simulated (SRL / virtual) games, other sports,
     leagues we don't model and fixtures not linked to one of our matches are taken out, with how many and
     examples -> real matches in our leagues, linked to ours (backend/execution/stake_link.py);
  2. per strategy, matches: linked -> predicted by the strategy's model inside its window -> with a fresh,
     open Stake price (backend/execution/bettable.py) -> with value after the selected-pick correction
     (backend/evaluation/picks.py) -> passing every rule of the strategy -> in the slip; and the same per
     selection, where every removal is counted so the steps add up;
  3. per chosen leg: the checks it passed with its numbers, and the model inputs that pushed most for and
     against it (XGBoost's own contributions, backend/api/routes_live.py);
  4. the strongest rejected selections with the rule each one failed, and the slips actually made.

Read-only: nothing is saved or sent. Prices only enter as the payout (value = chance x price - 1).
"""

from __future__ import annotations

import asyncio
import statistics
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    Competition,
    Match,
    StakeFixture,
    StakeOrder,
    StakeOutcome,
    Strategy,
    StrategyBet,
    Team,
)
from backend.execution.stake_parse import is_simulated
from backend.strategies.core import Candidate, best_per_market
from backend.strategies.engine import (
    REAL_MODES,
    fewest_legs,
    has_value_rule,
    leg_max_price,
    max_disagreement,
    models_agree,
    plan,
    sure_note,
    target_window,
)

SELECTION_LABEL = {("1x2", "home"): "{home} to win", ("1x2", "draw"): "Draw", ("1x2", "away"): "{away} to win",
                   ("ou25", "over"): "Over 2.5 goals", ("ou25", "under"): "Under 2.5 goals",
                   ("btts", "yes"): "Both teams score", ("btts", "no"): "Not both teams score"}
MARKET_NAMES = {"1x2": "home / draw / away", "ou25": "over / under 2.5 goals", "btts": "both teams to score"}
STAKE_MARKETS = {"1": "1x2", "29": "btts"}  # Betradar codes; 18 = totals (only "total=2.5" is ours)

# Stake fixtures that can't be bet, in the order they are taken out.
STAKE_GROUPS = (
    ("simulated", "Simulated (SRL / virtual) games",
     "computer-generated games such as \"Ligue 1 SRL\": not real matches, never analysed or bet"),
    ("other_sport", "Other sports", "not football"),
    ("untracked", "Leagues we don't model", "not one of our leagues, so the models have nothing to say"),
    ("unlinked", "Not linked to one of our matches",
     "in our leagues, but no match of ours fits it by date and team names, so it is never bet"),
)


def classify(fixture: StakeFixture) -> str:
    """Which group a Stake fixture falls in: one of STAKE_GROUPS' keys, or "linked" (usable)."""
    if is_simulated(fixture.name, fixture.tournament, fixture.country, fixture.home_name, fixture.away_name):
        return "simulated"
    if fixture.sport not in (None, "soccer"):
        return "other_sport"
    if fixture.league_code is None:
        return "untracked"
    if fixture.match_id is None:
        return "unlinked"
    return "linked"


def _minutes(now: datetime, then: datetime | None) -> float | None:
    return None if then is None else round((now - then).total_seconds() / 60, 1)


# --------------------------------------------------------------------------- 1. the Stake funnel

async def stake_funnel(session: AsyncSession, now: datetime) -> dict[str, Any]:
    fixtures = (await session.execute(select(StakeFixture).where(StakeFixture.start_time > now)
                                      .order_by(StakeFixture.start_time))).scalars().all()
    by_group: dict[str, list[StakeFixture]] = {}
    for f in fixtures:
        by_group.setdefault(classify(f), []).append(f)
    n_examples = cfg("slips.examples")
    groups = [{"key": key, "label": label, "why": why, "count": len(by_group.get(key, [])),
               "examples": [{"name": f.name, "tournament": f.tournament, "country": f.country,
                             "detail": f.link_detail if key == "unlinked" else None}
                            for f in by_group.get(key, [])[:n_examples]]}
              for key, label, why in STAKE_GROUPS]
    untracked = Counter((f.country, f.tournament) for f in by_group.get("untracked", []))
    linked = by_group.get("linked", [])
    linked_match_ids = sorted({f.match_id for f in linked})

    # How fresh the Stake prices on those fixtures are.
    outcomes = (await session.execute(
        select(StakeOutcome.seen_at, StakeOutcome.active, StakeOutcome.market_code, StakeOutcome.specifiers)
        .where(StakeOutcome.stake_fixture_id.in_([f.id for f in linked] or ["-"]),
               StakeOutcome.selection.is_not(None)))).all()
    ages = [_minutes(now, seen) for seen, *_ in outcomes]
    real_limit = cfg("strategies.real.price_max_age_minutes")
    paper_limit = cfg("strategies.stake_price_max_age_hours") * 60
    markets = Counter(STAKE_MARKETS.get(code) or ("ou25" if code == "18" and spec == "total=2.5" else "other")
                      for _, _, code, spec in outcomes)
    refresh = await session.get(AppSetting, "stake_price_refresh_result")
    return {
        "captured": len(fixtures),
        "groups": groups,
        "real_in_our_leagues": len(fixtures) - sum(g["count"] for g in groups[:3]),
        "linked": len(linked),
        "linked_matches": len(linked_match_ids),
        "linked_match_ids": linked_match_ids,
        "untracked_tournaments": [{"country": c, "tournament": t, "count": n}
                                  for (c, t), n in untracked.most_common(cfg("slips.tournaments"))],
        "prices": {
            "outcomes": len(outcomes),
            "open": sum(1 for _, active, *_ in outcomes if active),
            "newest_minutes": min(ages) if ages else None,
            "median_minutes": round(statistics.median(ages), 1) if ages else None,
            "oldest_minutes": max(ages) if ages else None,
            "fresh_real": sum(1 for a in ages if not real_limit or a <= real_limit),
            "fresh_paper": sum(1 for a in ages if a <= paper_limit),
            "real_limit_minutes": real_limit, "paper_limit_minutes": paper_limit,
            "markets": dict(markets),
            "last_refresh": refresh.value if refresh and isinstance(refresh.value, dict) else None,
        },
    }


# --------------------------------------------------------------------------- 2. per strategy

def _rule_text(code: str, c: Candidate, s: Strategy, leg_edge: float, max_price: float, real: bool = True) -> str:
    if code == "market":
        return f"{MARKET_NAMES.get(c.market, c.market)} is not one of this strategy's markets"
    if code == "no_value":
        return f"no value: {c.edge:+.1%} (needs {leg_edge:.0%}+)"
    if code == "correction":
        p_raw = c.p if c.p_raw is None else c.p_raw
        return (f"value {p_raw * c.price - 1:+.1%} on the model's own {p_raw:.0%}, but {c.edge:+.1%} after the pick correction "
                f"({c.p:.0%}; needs {leg_edge:.0%}+)")
    if code == "band":
        return f"chance {c.p:.0%} is outside this strategy's {s.min_prob:.0%}–{s.max_prob:.0%} band"
    if code == "price":
        return f"price {c.price:.2f} is outside this strategy's {s.min_price:g}–{max_price:g} odds range"
    if code == "agree":
        if c.models_low is None or c.models_n < cfg("strategies.simple.min_models"):
            return f"only {c.models_n} model(s) have a chance for it (needs {cfg('strategies.simple.min_models')})"
        return (f"{s.model} says {c.p:.0%} but another model only {c.models_low:.0%} "
                f"(at most {max_disagreement(real):.0%} apart)")
    if code == "outcome":
        return "no Stake outcome to bet on (real money needs one)"
    return code


# Selection funnel: rules in the order they are counted (a selection failing several counts at the first).
RULE_ORDER = ("market", "no_value", "correction", "band", "price", "agree", "outcome")
RULE_LABELS = {"used": "Already bet by this strategy",
               "taken": "Real money already on it from another strategy", "unpriced": "No usable price",
               "paper_league": "New league, paper only until it shows results",
               "market": "Market not used by this strategy", "no_value": "No value by the model's chance",
               "correction": "Value removed by the pick correction", "band": "Chance outside the strategy's band",
               "price": "Odds outside the strategy's range", "agree": "The other models disagree",
               "outcome": "No Stake outcome (real money)",
               "not_sure": "Not very sure (only-very-sure mode)", "not_chosen": "Passed, but not chosen"}


def first_rule(row: dict[str, Any], leg_edge: float, own_floor: float | None = None) -> str | None:
    """The first rule (RULE_ORDER) a traced selection fails; None = a candidate. "edge" is split into
    "no_value" (no value even by the model's own chance) and "correction" (the pick correction took it). With
    `own_floor` (engine.plan: no slip fitted with value after the correction) that much value by the model's own
    chance is enough."""
    failed = set(row.get("failed") or [])
    if "edge" in failed:
        c = row["candidate"]
        failed.discard("edge")
        if own_floor is None or c.own_edge < own_floor:
            failed.add("correction" if c.own_edge >= leg_edge else "no_value")
    return next((code for code in RULE_ORDER if code in failed), None)


def _chosen(planned: dict[str, Any]) -> list[Candidate]:
    out = []
    for item in planned["bets"]:
        out.extend(item["multi"].legs if "multi" in item else [item["single"]])
    return out


def _not_chosen_reason(s: Strategy, planned: dict[str, Any], c: Candidate, chosen: list[Candidate]) -> str:
    notes, why = planned["notes"], planned.get("why")
    if s.bet_style == "multi":
        if not planned["bets"]:
            return why or "no slip could be built"
        if any(x.match_id == c.match_id for x in chosen):
            return "another selection on the same match is in the slip (one leg per match)"
        if s.pick_by == "chance":
            if s.target_odds:
                matches = f"{len(chosen)}-match "
                return (f"not part of the likeliest {matches}slip at or under {s.target_odds:g} odds "
                        f"(other picks give the slip a better chance, or it would go over the odds)")
            return f"the {len(chosen)} likeliest picks were chosen"
        if s.target_odds:
            return f"not part of the best slip near {s.target_odds:g} odds (highest chance x odds wins)"
        return f"the {s.multi_legs} legs with more value were chosen"
    if c not in best_per_market(planned.get("pool") or []):
        return "another selection on this match and market has more value"
    if why or notes:
        return why or notes[0]
    if s.kind == "compound":
        return "a ladder bets one step at a time: the pick with more value was chosen"
    return "stake would be below the minimum"


async def _match_rows(session: AsyncSession, ids: set[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    home, away = aliased(Team), aliased(Team)
    rows = (await session.execute(
        select(Match, home.name, away.name, Competition.code, Competition.name)
        .join(home, home.id == Match.home_team_id).join(away, away.id == Match.away_team_id)
        .join(Competition, Competition.id == Match.competition_id).where(Match.id.in_(ids)))).all()
    fixtures = dict((await session.execute(select(StakeFixture.match_id, StakeFixture.name).where(
        StakeFixture.match_id.in_(ids)))).all())
    return {m.id: {"match_id": m.id, "home": h, "away": a, "match": f"{h} v {a}", "league": code,
                   "league_name": name, "kickoff_at": m.kickoff_at, "date": m.match_date,
                   "stake_name": fixtures.get(m.id)} for m, h, a, code, name in rows}


def _pick(c: Candidate | dict[str, Any], match: dict[str, Any]) -> str:
    market, selection = (c.market, c.selection) if isinstance(c, Candidate) else (c["market"], c["selection"])
    return SELECTION_LABEL[(market, selection)].format(home=match["home"], away=match["away"])


def _row(c: Candidate, match: dict[str, Any], ages: dict[str, float | None]) -> dict[str, Any]:
    return {**match, "market": c.market, "selection": c.selection, "pick": _pick(c, match), "price": c.price,
            "price_source": c.price_source, "price_age_minutes": ages.get(c.outcome_id or ""),
            "implied": round(1 / c.price, 4), "p_raw": round(c.p if c.p_raw is None else c.p_raw, 4),
            "p": round(c.p, 4), "edge": round(c.edge, 4), "edge_raw": round((c.p if c.p_raw is None else c.p_raw) * c.price - 1, 4),
            "fair_price": round(1 / c.p, 2) if c.p > 0 else None}


def _checks(c: Candidate, s: Strategy, leg_edge: float, real: bool, row: dict[str, Any],
            sure: dict[str, Any] | None, own_floor: float | None = None) -> list[str]:
    """Why this leg passed: every rule it met, with its numbers."""
    out = []
    if c.price_source == "stake":
        out.append(f"Real match in {row['league_name']}, linked to Stake's “{row['stake_name']}”")
        limit = cfg("strategies.real.price_max_age_minutes") if real else cfg("strategies.stake_price_max_age_hours") * 60
        age = row["price_age_minutes"]
        out.append(f"Stake price {c.price:.2f}, open, refreshed {age:.0f} min ago"
                   + (f" (limit {limit:g} min)" if limit else "") if age is not None else f"Stake price {c.price:.2f}, open")
    else:
        out.append(f"Market-average price {c.price:.2f} (paper only: this can't be bet on Stake)")
    moved = abs(row["p_raw"] - c.p) >= 0.0005
    out.append(f"{s.model}: {row['p_raw']:.0%} → {c.p:.0%} after the pick correction" if moved
               else f"{s.model}: {c.p:.0%} (the pick correction left it unchanged)")
    out[-1] += f"; Stake's price says {1 / c.price:.0%}"
    if s.pick_by == "chance":
        disputed = cfg("strategies.simple.max_disagreement")
        if c.models_low is not None and c.p - c.models_low <= disputed:
            out.append(f"All {c.models_n} models agree: {c.models_low:.0%}–{c.models_high:.0%} "
                       f"(none more than {disputed:.0%} below {s.model})")
        elif c.models_low is not None:
            out.append(f"The {c.models_n} models disagree: {c.models_low:.0%}–{c.models_high:.0%} "
                       + ("(allowed)" if models_agree(c) else "(allowed on paper slips only: a real slip allows "
                          f"{max_disagreement(True):.0%} below {s.model})"))
        if own_floor is not None and c.edge < leg_edge:
            out.append(f"Value {c.own_edge:+.1%} by the model's own chance, {c.edge:+.1%} after the pick correction: no "
                       f"slip had value after it, so {own_floor:.0%}+ by the own chance is enough")
        else:
            out.append(f"Value {c.edge:+.1%} (each leg needs {leg_edge:.0%}+; the best chance among those decides)"
                       if has_value_rule(s) else
                       f"Value {c.edge:+.1%} (not required: this strategy picks the best chance for the odds)")
    else:
        out.append(f"Value {c.edge:+.1%} (each {'leg' if s.bet_style == 'multi' else 'bet'} needs {leg_edge:.0%}+)")
    if s.min_prob > 0 or s.max_prob < 1:
        out.append(f"Chance inside the {s.min_prob:.0%}–{s.max_prob:.0%} band")
    out.append(f"Odds inside {s.min_price:g}–{leg_max_price(s, real):g}"
               + (" (paper slips may go higher than real ones)" if leg_max_price(s, real) > s.max_price else ""))
    if sure:
        out.append(f"Very sure: {c.p:.0%} ≥ {sure['min_chance']:.0%} (only-very-sure mode)")
    if s.bet_style == "multi":
        out.append("One leg per match; legs treated as independent")
    return out


def _lean(e: dict[str, Any], market: str, selection: str) -> float:
    """How much an input pushed towards this selection (XGBoost log-odds contributions)."""
    if market == "1x2":
        return {"home": e["home"] - e["away"], "away": e["away"] - e["home"], "draw": e["draw"]}[selection]
    sign = 1 if selection in ("over", "yes") else -1
    return sign * (e["over25"] if market == "ou25" else e["btts"])


async def _reasons(match_ids: set[int]) -> dict[int, dict[str, Any]]:
    """Each input's push on the betting model for each match (the Live analysis explanation), or why not."""
    from backend.api.routes_analysis import live_features
    from backend.api.routes_live import explain_row

    frame = await asyncio.to_thread(live_features) if match_ids else None
    out: dict[int, dict[str, Any]] = {}
    for match_id in match_ids:
        hit = None if frame is None else frame[frame["match_id"] == match_id]
        if hit is None or hit.empty:
            out[match_id] = {"error": "no saved model inputs for this match yet (saved at each prediction refresh)"}
            continue
        try:
            out[match_id] = await asyncio.to_thread(explain_row, hit.reset_index(drop=True))
        except Exception as exc:  # no trained model yet, xgboost missing...
            out[match_id] = {"error": getattr(exc, "detail", None) or str(exc)}
    return out


def leg_reasons(explained: dict[str, Any] | None, market: str, selection: str) -> dict[str, Any] | None:
    if not explained:
        return None
    if "error" in explained:
        return {"error": explained["error"]}
    n = cfg("slips.reasons_per_leg")
    scored = [({k: e[k] for k in ("label", "side", "kind", "value")}, _lean(e, market, selection))
              for e in explained["inputs"]]
    pro = sorted((x for x in scored if x[1] > 0), key=lambda x: -x[1])[:n]
    con = sorted((x for x in scored if x[1] < 0), key=lambda x: x[1])[:max(1, n // 2)]
    return {"model": explained["model"], "variant": explained["variant"],
            "for": [{**e, "push": round(v, 4)} for e, v in pro], "against": [{**e, "push": round(v, 4)} for e, v in con]}


def _what_happens(s: Strategy, execution_on: bool, mode: str | None = None, chain_from: int | None = None,
                  flow_step: int | None = None) -> str:
    """What becomes of the slip shown. `mode` is the slip's own mode: a chain keeps the mode its slips were made
    in (engine.slip_mode), so it can differ from the strategy's current mode. `flow_step`: which slip of its flow
    it is (a flow is banked after max_slips_per_flow slips)."""
    return _flow_text(s, flow_step) + _mode_text(s, execution_on, mode, chain_from)


def _flow_text(s: Strategy, flow_step: int | None) -> str:
    if s.archived or not s.enabled or s.paused_reason or not flow_step or s.kind not in ("chain", "compound"):
        return ""
    last = flow_step >= s.max_slips_per_flow
    return (f"slip {flow_step} of at most {s.max_slips_per_flow} in its flow"
            + (" (the last: if it wins, everything is banked); " if last else "; "))


def _mode_text(s: Strategy, execution_on: bool, mode: str | None, chain_from: int | None) -> str:
    if s.archived:
        return "archived: never bets"
    if not s.enabled:
        return "switched off: this is only what it would build, nothing is bet"
    if s.paused_reason:
        return f"paused: {s.paused_reason}"
    mode = mode or s.mode
    rolled = (f"rolls on the winnings of slip #{chain_from} in that slip's own mode; "
              if chain_from is not None and mode != s.mode else "")
    if mode == "paper":
        return rolled + "paper: recorded as a pretend bet, never sent to Stake"
    if mode == "approve":
        return rolled + "approve: real money, waits for your click on the Approvals page"
    return (rolled + "auto: real money, sent by the Stake helper without a click (bets above the approval amount "
            "still wait)" + ("" if execution_on else "; Stake execution is OFF, so nothing goes out until you switch it on"))


async def strategy_view(session: AsyncSession, s: Strategy, linked_ids: set[int], execution_on: bool,
                        now: datetime) -> dict[str, Any]:
    trace: list[dict[str, Any]] = []
    planned = await plan(session, s, trace=trace)
    real = planned["real"]
    gathered = planned.get("gathered") or {}
    leg_edge, own_floor = gathered.get("leg_edge", s.min_edge), planned.get("own_floor")
    sure = planned.get("sure_mode")
    pool = planned.get("pool") or []
    not_sure = planned.get("not_sure") or []
    chosen = _chosen(planned)

    # Selections: every removal counted at its first failing rule, so the steps add up.
    fate = Counter()
    for row in trace:
        fate[row["stage"] if row["stage"] != "priced" else (first_rule(row, leg_edge, own_floor) or "candidate")] += 1
    selections = [{"key": "total", "label": "Selections with a model chance", "count": len(trace)}]
    selections += [{"key": k, "label": RULE_LABELS[k], "count": -fate[k]} for k in ("used", "paper_league", "taken", "unpriced", *RULE_ORDER)]
    selections.append({"key": "candidates", "label": "Pass every rule", "count": fate["candidate"]})
    if sure and not sure["blocked"]:
        selections.append({"key": "not_sure", "label": RULE_LABELS["not_sure"], "count": -len(not_sure)})
    blocked = fate["candidate"] - len(not_sure) - len(pool)  # plan stopped before choosing (only-very-sure wait)
    if blocked:
        selections.append({"key": "blocked", "label": f"Held back: {planned['why']}", "count": -blocked})
    selections.append({"key": "not_chosen", "label": RULE_LABELS["not_chosen"], "count": -(len(pool) - len(chosen))})
    selections.append({"key": "chosen", "label": "In the slip" if s.bet_style == "multi" else "Bets", "count": len(chosen)})

    # Matches, Stake path only (market-average prices are counted apart: they can't be bet on Stake).
    priced_rows = [r for r in trace if r["stage"] == "priced"]
    on_stake = [r for r in priced_rows if r["candidate"].price_source == "stake"]
    analysed = set(gathered.get("match_ids") or [])
    real_age = cfg("strategies.real.price_max_age_minutes")
    predicted = linked_ids & analysed
    corrected = {r["match_id"] for r in on_stake if r["candidate"].edge >= leg_edge}
    if own_floor is not None:
        value_step = {"key": "value", "label": "With value by the model's own chance",
                      "count": len(corrected | {r["match_id"] for r in on_stake
                                                if r["candidate"].own_edge >= own_floor}),
                      "note": f"no slip fits from the {len(corrected)} with value after the pick correction alone"
                              if corrected else "no match has value after the pick correction"}
    elif has_value_rule(s):
        value_step = {"key": "value", "label": "With value after the pick correction", "count": len(corrected),
                      "note": f"chance x price - 1 of at least {leg_edge:.0%} on some selection"}
    else:
        value_step = {"key": "value", "label": "Value not required (best chance for the odds)",
                      "count": len({r["match_id"] for r in on_stake}),
                      "note": "the simple setup picks by the model's chance, not by value"}
    funnel = [
        {"key": "predicted", "label": f"Predicted by {s.model} (next {cfg('strategies.lookahead_days')} days)",
         "count": len(predicted),
         "note": f"{len(linked_ids) - len(predicted)} linked matches are outside the window, kick off within "
                 f"{cfg('strategies.min_minutes_before_kickoff')} min or aren't in its leagues"},
        {"key": "priced", "label": "With an open Stake price" if real and not real_age else "With a fresh, open Stake price",
         "count": len({r["match_id"] for r in on_stake}),
         "note": (f"Stake prices must be under {real_age} min old" if real_age
                  else "the market must be open on Stake; Stake bets at its own current price")
                 if real else f"paper: Stake prices under {cfg('strategies.stake_price_max_age_hours')} h old"},
        value_step,
        {"key": "rules", "label": "Pass every rule of the strategy",
         "count": len({c.match_id for c in pool if c.price_source == "stake"}),
         "note": ("odds per match, " + ("all models agree" if max_disagreement(real) < 1
                                        else f"at least {cfg('strategies.simple.min_models')} models have a chance for it")
                  if s.pick_by == "chance" else "markets, chance band, odds range")
                 + (", only-very-sure" if sure else "")},
        {"key": "chosen", "label": "In the slip" if s.bet_style == "multi" else "Bet",
         "count": len({c.match_id for c in chosen if c.price_source == "stake"}),
         "note": ("the best combination of legs, one per match" if s.bet_style == "multi"
                  else f"best selection per match and market, at most {s.max_flows_per_day} new bets a day")},
    ]
    avg_rows = [r for r in priced_rows if r["candidate"].price_source == "market_avg"]
    market_avg = {"matches": len({r["match_id"] for r in avg_rows}),
                  "candidates": sum(1 for c in pool if c.price_source == "market_avg"),
                  "chosen": sum(1 for c in chosen if c.price_source == "market_avg")}

    # Strongest rejected selections, with the rule each failed.
    rejected: list[tuple[Candidate, str]] = []
    for row in priced_rows:
        code = first_rule(row, leg_edge, own_floor)
        if code:
            rejected.append((row["candidate"], _rule_text(code, row["candidate"], s, leg_edge,
                                                          leg_max_price(s, real), real)))
    rejected += [(c, f"chance {c.p:.0%} is below the {sure['min_chance']:.0%} only-very-sure bar") for c in not_sure]
    rejected += [(c, _not_chosen_reason(s, planned, c, chosen)) for c in pool if c not in chosen]
    rejected.sort(key=lambda x: -x[0].edge)
    rejected = rejected[: cfg("slips.near_misses")]

    ids = {c.match_id for c in chosen} | {c.match_id for c, _ in rejected}
    matches = await _match_rows(session, ids)
    outcome_ids = [c.outcome_id for c in [*chosen, *(c for c, _ in rejected)] if c.outcome_id]
    ages = {o: _minutes(now, seen) for o, seen in (await session.execute(
        select(StakeOutcome.outcome_id, StakeOutcome.seen_at).where(
            StakeOutcome.outcome_id.in_(outcome_ids or ["-"])))).all()}
    explained = await _reasons({c.match_id for c in chosen})

    def leg(c: Candidate) -> dict[str, Any]:
        row = _row(c, matches[c.match_id], ages)
        return {**row, "checks": _checks(c, s, leg_edge, real, row, sure, own_floor),
                "reasons": leg_reasons(explained.get(c.match_id), c.market, c.selection)}

    bets = []
    for item in planned["bets"]:
        legs = list(item["multi"].legs) if "multi" in item else [item["single"]]
        chosen_bet = item.get("multi") or item["single"]
        p_raw = 1.0
        for c in legs:
            p_raw *= c.p if c.p_raw is None else c.p_raw
        stake = item["stake"]
        bets.append({"type": "multi" if "multi" in item else "single", "legs": [leg(c) for c in legs],
                     "price": round(chosen_bet.price, 3), "p": round(chosen_bet.p, 4), "p_raw": round(p_raw, 4),
                     "edge": round(chosen_bet.edge, 4), "stake": stake, "returns": round(stake * chosen_bet.price, 2),
                     "expected_profit": round(stake * chosen_bet.edge, 2)})

    notes = ([sure_note(sure)] if sure and not sure["blocked"] else []) + list(planned["notes"])
    if not planned["bets"] and not notes:
        notes.append("no selection passed its filters (value, price and chance limits)")
    return {
        "id": s.id, "name": s.name, "enabled": s.enabled, "mode": s.mode, "real": real, "archived": s.archived,
        "paused": s.paused_reason, "bet_style": s.bet_style, "kind": s.kind, "model": s.model,
        "what_happens": _what_happens(s, execution_on, planned.get("mode"), planned.get("chain_from"),
                                      planned.get("flow_step")),
        "rules": {"leg_edge": leg_edge, "own_floor": own_floor,
                  "fewest_legs": fewest_legs(s) if s.pick_by == "chance" else s.multi_legs,
                  "min_edge": s.min_edge, "min_prob": s.min_prob, "max_prob": s.max_prob,
                  "min_price": s.min_price, "max_price": leg_max_price(s, real), "markets": s.markets, "leagues": s.leagues,
                  "max_slips_per_flow": s.max_slips_per_flow, "max_flows_per_day": s.max_flows_per_day,
                  "flow_step": planned.get("flow_step"), "multi_legs": s.multi_legs, "target_odds": s.target_odds,
                  "target_window": target_window(s), "pick_by": s.pick_by, "value_rule": has_value_rule(s),
                  "stake_pct": s.stake_pct, "kelly_fraction": s.kelly_fraction, "starting_bet": s.starting_bet,
                  "reinvest_pct": s.reinvest_pct, "max_stake": s.max_stake},
        "available": planned["available"], "wallet": planned.get("wallet"), "ladder_stake": planned.get("ladder_stake"),
        "analysed": planned["analysed"], "candidates": planned["candidates"],
        "funnel": funnel, "selections": selections, "market_avg": market_avg,
        "bets": bets, "notes": notes, "skipped": planned["skipped"], "sure_mode": sure,
        "rejected_prices": dict(gathered.get("rejected") or {}),
        "near_misses": [{**_row(c, matches[c.match_id], ages), "reason": why} for c, why in rejected],
    }


# --------------------------------------------------------------------------- 4. slips actually made

async def history(session: AsyncSession, limit: int) -> list[dict[str, Any]]:
    from backend.api.routes_bet_results import legs_by_bet

    rows = (await session.execute(
        select(StrategyBet, Strategy.name, StakeOrder.status)
        .join(Strategy, Strategy.id == StrategyBet.strategy_id)
        .join(StakeOrder, StakeOrder.id == StrategyBet.stake_order_id, isouter=True)
        .order_by(StrategyBet.id.desc()).limit(limit))).all()
    legs = await legs_by_bet(session, {b.id for b, *_ in rows})
    ids = {leg["match_id"] for b, *_ in rows for leg in (b.legs or [])} | {b.match_id for b, *_ in rows}
    matches = await _match_rows(session, ids)
    out = []
    for b, name, order_status in rows:
        results = {leg["leg_index"]: leg for leg in legs.get(b.id, [])}
        slip_legs = []
        for i, raw in enumerate(b.legs or []):
            match = matches.get(raw["match_id"])
            result = results.get(i) or {}
            slip_legs.append({"match_id": raw["match_id"], "match": match["match"] if match else None,
                              "league": match["league"] if match else None,
                              "pick": _pick(raw, match) if match else f"{raw['market']} {raw['selection']}",
                              "price": raw.get("price"), "p": raw.get("p"), "p_raw": raw.get("p_raw"),
                              "price_source": raw.get("price_source"), "status": result.get("status", "open"),
                              "score": result.get("score"), "stake_result": result.get("stake_result"),
                              "mismatch": result.get("mismatch")})
        out.append({"id": b.id, "strategy": name, "mode": b.mode, "type": "multi" if b.market == "multi" else "single",
                    "price": b.price, "p": b.p_model, "edge": b.edge, "stake": b.stake, "status": b.status,
                    "profit": b.profit, "order_status": order_status, "stake_result": b.stake_result,
                    "stake_payout": b.stake_payout, "created_at": b.created_at, "settled_at": b.settled_at,
                    "legs": slip_legs})
    return out


# --------------------------------------------------------------------------- the page

async def view(session: AsyncSession) -> dict[str, Any]:
    now = datetime.now(UTC)
    stake = await stake_funnel(session, now)
    strategies = (await session.execute(select(Strategy).where(Strategy.archived.is_(False))
                                        .order_by(Strategy.enabled.desc(), Strategy.id))).scalars().all()
    execution = await session.get(AppSetting, "stake_execution_enabled")
    execution_on = bool(execution and execution.value)
    linked = set(stake["linked_match_ids"])
    views = [await strategy_view(session, s, linked, execution_on, now) for s in strategies]
    from backend.evaluation.picks import load_state

    picks = await load_state(session)
    return {
        "at": now, "today": date.today(), "stake": stake, "strategies": views,
        "history": await history(session, cfg("slips.history")),
        "execution_on": execution_on,
        "real_modes": list(REAL_MODES),
        "correction": {"active": bool(picks.get("active")) and bool(cfg("picks.apply_to_strategies")),
                       "picks": picks.get("n_unique", 0)},
        "tracked_leagues": [{"code": lg["code"], "name": lg["name"]} for lg in cfg("leagues")],
        "window_days": cfg("strategies.lookahead_days"),
        "kickoff_cutoff": (now + timedelta(minutes=cfg("strategies.min_minutes_before_kickoff"))).isoformat(),
    }
