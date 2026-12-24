"""Automatic tuning of the model settings (XGBoost's tree settings, the neural net's size and learning rate, how firmly
the regression is held back).

Why: these were set by hand (model review, "settings chosen by hand"). Nothing searched them.

How, for each model family, inside a training run, after the input groups are chosen and on those groups:
1. Seasons. The latest training.auto_select_holdout_seasons stay out, as for the input selection, so the seasons the
   app reports on are not the ones the settings were chosen on. Of the seasons before them, the last
   tuning.confirm_seasons are the confirm seasons, and the tuning.search_seasons before those are the search seasons.
2. Search. Every try is a walk-forward back-test of the global model on the search seasons, each season predicted by
   a model trained only on earlier seasons. The score is the held-out log loss averaged over
   training.auto_select_markets. Try 0 is the current settings. The first part of the tries draws settings at
   random from tuning.space.<family>. The last tuning.refine_share draws near the best so far. Stops after
   tuning.<family>.trials tries or tuning.<family>.max_minutes.
3. Confirm. The tuning.top_k best tries and the current settings are scored again on the confirm seasons, which the
   search never saw, over tuning.confirm_seeds seeds. This guards against picking a try that was only lucky.
4. Adopt. The best confirmed try is adopted only if it beats the current settings there by tuning.min_gain and the
   interval of its per-match gain lies above zero. Otherwise the current settings stay.

Adopted settings are written to data/tuned_settings.json (backend/core/settings.py), between settings.toml and the
owner's own Settings-page changes. A setting the owner changed is never tuned. Tuning runs again when the last one is
older than tuning.every_days, when the chosen input groups changed since, or when a run asks for it. A model family
that was never tuned is tuned at the next run, on its own.
Never uses odds: it scores the same odds-free models on results only.
"""

from __future__ import annotations

import math
import random
import time
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from backend.core import settings as settings_module
from backend.core.settings import cfg

PROGRESS_KEY = "tuning_search"  # progress events of the tries go here, and are dropped from the run's results after


def _get(tree: dict[str, Any], dotted: str) -> Any:
    node: Any = tree
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def as_patch(family: str, values: dict[str, Any]) -> dict[str, Any]:
    """{"params.eta": 0.05, "width": 256} -> {"training": {family: {"params": {"eta": 0.05}, "width": 256}}}."""
    inner: dict[str, Any] = {}
    for dotted, value in values.items():
        node = inner
        *parents, leaf = dotted.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return {"training": {family: inner}}


def space(family: str) -> dict[str, dict[str, Any]]:
    """The settings to search for `family`, minus any the owner set on the Settings page (theirs always win)."""
    owner = settings_module.overrides().get("training", {}).get(family, {})
    return {k: v for k, v in (cfg("tuning.space").get(family) or {}).items() if _get(owner, k) is None}


def current(family: str, keys: list[str]) -> dict[str, Any]:
    return {k: cfg(f"training.{family}.{k}") for k in keys}


def _clean(spec: dict[str, Any], value: float) -> Any:
    if "choices" in spec:
        return value
    value = min(max(value, spec["low"]), spec["high"])
    return int(round(value)) if spec.get("int") else float(f"{value:.4g}")


def draw(spec: dict[str, Any], rng: random.Random) -> Any:
    """A random value from one setting's range: log-uniform for log ranges, a whole number for int ones."""
    if "choices" in spec:
        return rng.choice(list(spec["choices"]))
    low, high = spec["low"], spec["high"]
    if spec.get("log"):
        return _clean(spec, math.exp(rng.uniform(math.log(low), math.log(high))))
    if spec.get("int"):
        return rng.randint(int(low), int(high))
    return _clean(spec, rng.uniform(low, high))


def nudge(spec: dict[str, Any], value: Any, rng: random.Random, scale: float) -> Any:
    """A value near `value`: within `scale` of the range (in log terms for log ranges); a neighbour for choices."""
    if "choices" in spec:
        choices = list(spec["choices"])
        i = choices.index(value) if value in choices else rng.randrange(len(choices))
        return choices[min(max(i + rng.choice((-1, 0, 1)), 0), len(choices) - 1)]
    low, high = spec["low"], spec["high"]
    if spec.get("log"):
        span = math.log(high) - math.log(low)
        return _clean(spec, math.exp(math.log(max(value, low)) + rng.uniform(-scale, scale) * span))
    moved = value + rng.uniform(-scale, scale) * (high - low)
    if spec.get("int"):
        moved = value + rng.choice((-1, 0, 1)) if round(moved) == value else moved
    return _clean(spec, moved)


def seasons_for(feats: pd.DataFrame) -> tuple[list[int], list[int]] | None:
    """(search seasons, confirm seasons) before the held-out seasons; None when there are too few."""
    from backend.models.ml import training_rows

    seasons = sorted(int(s) for s in training_rows(feats)["season"].unique())
    holdout = int(cfg("training.auto_select_holdout_seasons"))
    usable = seasons[:len(seasons) - holdout] if holdout and len(seasons) > holdout + 1 else seasons
    search_n, confirm_n = int(cfg("tuning.search_seasons")), int(cfg("tuning.confirm_seasons"))
    # The earliest usable season only trains (a season needs earlier seasons to be predicted).
    if len(usable) < search_n + confirm_n + 1:
        return None
    return usable[-(search_n + confirm_n):-confirm_n], usable[-confirm_n:]


def score(feats: pd.DataFrame, family: str, values: dict[str, Any], first: int, last: int, seeds: int,
          report: Any, extra: dict[str, Any] | None = None) -> pd.DataFrame:
    """Per match of seasons first..last: each market's log loss and `loss`, their mean over
    training.auto_select_markets, averaged over `seeds` seeds, with `values` as the family's settings."""
    from backend.models.ml import seed_offset, walk_forward
    from backend.models.uncertainty import market_match_losses

    data = feats[feats["season"] <= last]
    markets = list(cfg("training.auto_select_markets"))
    patch = settings_module.deep_merge(as_patch(family, values), extra or {})
    frames = []
    with settings_module.trial(patch):
        for k in range(seeds):
            with seed_offset(k):
                preds, _ = walk_forward(data, family, first, report, per_league=False)
            frames.append(market_match_losses(preds["global"], data, ["1x2", "ou25", "btts"]))
    out = pd.concat(frames).groupby("match_id", as_index=False).mean()
    out["loss"] = out[[m for m in markets if m in out]].mean(axis=1)
    return out


def tune_family(feats: pd.DataFrame, family: str, report: Any, rng: random.Random | None = None) -> dict[str, Any]:
    """Search, confirm and (maybe) adopt settings for one family. Returns the report kept with the run; its "adopt"
    holds the settings to write, or None."""
    from backend.models.uncertainty import paired

    started = time.monotonic()
    rng = rng or random.Random(int(cfg("training.seed")))
    specs = space(family)
    if not specs:
        return {"skipped": "nothing to tune (every setting in its search space was set by you)", "adopt": None}
    split = seasons_for(feats)
    if split is None:
        return {"skipped": "too few seasons to tune on", "adopt": None}
    search, confirm = split
    keys = list(specs)
    base = current(family, keys)
    budget = cfg(f"tuning.{family}")
    trials, limit = int(budget["trials"]), float(budget["max_minutes"]) * 60
    search_extra = dict(cfg("tuning.search_overrides").get(family) or {})
    extra = {"training": {family: search_extra}} if search_extra else None
    refine_from = int(round(trials * (1 - float(cfg("tuning.refine_share")))))

    tried: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    for i in range(trials):
        if i and time.monotonic() - started > limit:
            break
        if i == 0:
            values = dict(base)
        elif i < refine_from or best is None:
            values = {k: draw(specs[k], rng) for k in keys}
        else:
            values = {k: nudge(specs[k], best["values"][k], rng, float(cfg("tuning.refine_scale"))) for k in keys}
        if any(t["values"] == values for t in tried):
            continue
        report.stage(PROGRESS_KEY, "tuning", f"Tuning {family}: try {i + 1} of {trials} "
                     f"(seasons {search[0]}–{search[-1]})")
        t0 = time.monotonic()
        loss = float(score(feats, family, values, search[0], search[-1], 1, report, extra)["loss"].mean())
        entry = {"values": values, "search_loss": round(loss, 5), "seconds": round(time.monotonic() - t0, 1),
                 "current": i == 0}
        tried.append(entry)
        if best is None or loss < best["search_loss"]:
            best = entry
    report.finish_model()

    # Confirm the best tries on the confirm seasons, against the current settings, over several seeds.
    seeds = max(1, int(cfg("tuning.confirm_seeds")))
    ranked = sorted((t for t in tried if not t["current"]), key=lambda t: t["search_loss"])[:int(cfg("tuning.top_k"))]
    report.stage(PROGRESS_KEY, "tuning", f"Tuning {family}: checking the current settings on {confirm[0]}")
    base_frame = score(feats, family, base, confirm[0], confirm[-1], seeds, report)
    base_loss = float(base_frame["loss"].mean())
    checked = []
    for n, entry in enumerate(ranked, start=1):
        report.stage(PROGRESS_KEY, "tuning", f"Tuning {family}: checking candidate {n} of {len(ranked)} "
                     f"on {confirm[0]}")
        frame = score(feats, family, entry["values"], confirm[0], confirm[-1], seeds, report)
        gain_interval = paired(frame, base_frame)  # base - candidate per match: above zero = the candidate is better
        checked.append({**entry, "confirm_loss": round(float(frame["loss"].mean()), 5),
                        "gain": round(base_loss - float(frame["loss"].mean()), 5), "gain_interval": gain_interval})
    report.finish_model()
    winner = max(checked, key=lambda c: c["gain"], default=None)
    adopt = bool(winner and winner["gain"] >= cfg("tuning.min_gain") and winner["gain_interval"]["clear"]
                 and winner["gain_interval"]["mean"] > 0)
    why = ("adopted: better than the current settings on the confirm seasons, clear of chance" if adopt else
           "kept the current settings: no try beat them on the confirm seasons by tuning.min_gain, clear of chance")
    return {"search_seasons": search, "confirm_seasons": confirm, "current": base,
            "current_confirm_loss": round(base_loss, 5), "tries": tried, "checked": checked,
            "winner": winner, "adopted": adopt, "why": why, "seeds": seeds,
            "seconds": round(time.monotonic() - started, 1), "adopt": winner["values"] if adopt and winner else None}


def due(groups: dict[str, bool], families: list[str], forced: bool = False) -> str | None:
    """Why tuning should run now, or None. Due when asked, never tuned, older than tuning.every_days, or the chosen
    input groups changed since (the best settings depend on the inputs)."""
    if not cfg("tuning.enabled") or not families:
        return None
    if forced:
        return "asked for in this run"
    meta = settings_module.tuned().get("meta") or {}
    if not meta.get("at"):
        return "never tuned"
    if sorted(g for g, on in groups.items() if on) != sorted(meta.get("groups") or []) and cfg("tuning.on_group_change"):
        return "the chosen input groups changed since the last tuning"
    age = datetime.now(UTC) - datetime.fromisoformat(meta["at"])
    if age.total_seconds() > float(cfg("tuning.every_days")) * 86400:
        return f"the last tuning is {age.days} days old"
    missing = [f for f in families if f not in (meta.get("families") or {})]
    return f"{', '.join(missing)} never tuned" if missing else None


def run(feats: pd.DataFrame, groups: dict[str, bool], families: list[str], report: Any,
        forced: bool = False) -> dict[str, Any]:
    """Tune every family when due and write what was adopted. Returns the report kept with the training run."""
    reason, before = due(groups, families, forced), settings_module.tuned().get("meta") or {}
    if reason is None:
        return {"ran": False, "why": "not due", "last": before.get("at")}
    tuned_before = before.get("families") or {}
    # Due only because a family is new: tune that one, and leave the others and their date alone.
    only_new = tuned_before and not forced and due(groups, [f for f in families if f in tuned_before]) is None
    families = [f for f in families if cfg("tuning.space").get(f) and not (only_new and f in tuned_before)]
    out: dict[str, Any] = {"ran": True, "why": reason, "families": {}}
    values = settings_module.tuned().get("values") or {}
    for family in families:
        result = tune_family(feats, family, report)
        out["families"][family] = {k: v for k, v in result.items() if k != "adopt"}
        if result.get("adopt"):
            values = settings_module.deep_merge(values, as_patch(family, result["adopt"]))
    report.results.pop(PROGRESS_KEY, None)
    done = {f: {"adopted": r.get("adopted", False), "gain": (r.get("winner") or {}).get("gain")}
            for f, r in out["families"].items()}
    meta = {"at": before["at"] if only_new else datetime.now(UTC).isoformat(),
            "groups": sorted(g for g, on in groups.items() if on), "families": {**tuned_before, **done}}
    settings_module.save_tuned(values, meta)
    return out
