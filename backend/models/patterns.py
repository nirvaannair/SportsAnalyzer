"""Pattern finder: where the betting model is systematically wrong, and a corrector that learns from it.

Input: every finished match with an out-of-sample prediction of the betting model (the walk-forward
backtest, where each season was predicted by models trained only on earlier seasons, plus the forward
test's locked live predictions), joined to the point-in-time features of backend/models/features.py.
Football data and the model's own chances only: never odds (README §5.0).

1. Segments. Each "facet" in settings (patterns.facets: league, Elo gap, favourite, season stage, rest,
   European games, promoted sides, form, head to head, news mood, missing regulars, scoring level...)
   cuts the matches into bins; a segment is one bin, or two bins of different facets together.
2. Tests. Per segment and selection (home / draw / away win, over 2.5, both teams score):
   gap = how often it happened - the model's average chance, and z = (sum y - sum p) / sqrt(sum p(1-p)),
   which under "the model is calibrated here" is standard normal. Benjamini-Hochberg keeps the false
   discovery rate at patterns.fdr over all tests. A pair must beat both of its halves (else the single
   facet already says it).
3. Out of time. Patterns are found on the earlier seasons and must hold on the latest
   patterns.confirm_seasons (same direction, one-sided BH at patterns.confirm_fdr, and the shift learned on
   the earlier seasons must lower log loss on the later ones). Only those are "confirmed".
4. Corrector. A small regularised softmax model on top of the model's own log chances:
       eta_k = s * log p_k + c_k + sum_j w_j * [match in pattern j and j is about class k]
   (s ~ 1, c ~ 0, w ~ 0 a priori, so with no evidence it changes nothing). Tested walk-forward by season
   (patterns mined and corrector fitted on earlier seasons only, scored on the next one); backend/patterns.py
   adopts it per market only when it beats the raw model there.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, log_softmax, softmax
from scipy.stats import norm

from backend.core.settings import cfg
from backend.models.features import assert_features_odds_free

# market, selection, probability column, outcome column (names, not tunables)
SELECTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("1x2", "home", "p_home", "y_home"), ("1x2", "draw", "p_draw", "y_draw"), ("1x2", "away", "p_away", "y_away"),
    ("ou25", "over", "p_over25", "y_over25"), ("btts", "yes", "p_btts", "y_btts"),
)
MARKETS: dict[str, tuple[str, ...]] = {"1x2": ("home", "draw", "away"), "ou25": ("under", "over"), "btts": ("no", "yes")}
SELECTION_WORDS = {"home": "a home win", "draw": "a draw", "away": "an away win", "over": "over 2.5 goals",
                   "yes": "both teams scoring"}
PROB_COLUMNS = ("p_home", "p_draw", "p_away", "p_over25", "p_btts")


# ----------------------------------------------------------------------------- data

def prepare(feats: pd.DataFrame, preds: pd.DataFrame) -> pd.DataFrame:
    """Finished matches with a prediction: features + the model's chances + outcomes + derived columns."""
    assert_features_odds_free(preds.columns)
    frame = preds[["match_id", *PROB_COLUMNS, *(c for c in ("source",) if c in preds)]].merge(
        feats, on="match_id", how="inner")
    frame = frame[frame["y_1x2"].notna() & frame[list(PROB_COLUMNS)].notna().all(axis=1)].copy()
    return add_derived(frame).sort_values(["date", "match_id"]).reset_index(drop=True)


def add_derived(frame: pd.DataFrame) -> pd.DataFrame:
    """Columns the facets can use beyond the features: outcomes per selection and a few combinations."""
    frame = frame.copy()
    if "y_1x2" in frame:
        y = frame["y_1x2"]
        frame["y_home"], frame["y_draw"], frame["y_away"] = ((y == k).astype(float).where(y.notna()) for k in range(3))
    frame["fav_margin"] = frame["p_home"] - frame["p_away"]  # the model's own favourite (never a price)
    frame["top_p"] = frame[["p_home", "p_draw", "p_away"]].max(axis=1)
    frame["goals_ratings"] = frame["rating_xg_home"] + frame["rating_xg_away"]
    frame["rest_diff"] = frame["home_rest_days"] - frame["away_rest_days"]
    return frame


# ----------------------------------------------------------------------------- segments

@dataclass
class Condition:
    facet: str
    index: int
    label: str
    column: str


def _league_names() -> dict[str, str]:
    return {lg["code"]: lg["name"] for lg in cfg("leagues")}


def conditions(frame: pd.DataFrame) -> tuple[list[Condition], np.ndarray]:
    """Every facet bin as a condition, and the (matches x conditions) boolean matrix."""
    out: list[Condition] = []
    masks: list[np.ndarray] = []
    for facet in cfg("patterns.facets"):
        column = facet["column"]
        if column not in frame:
            continue
        values = frame[column]
        if facet["kind"] == "category":
            names = _league_names() if column == "league" else {}
            for i, value in enumerate(sorted(values.dropna().unique(), key=str)):
                word = calendar.month_name[int(value)] if column == "month" else names.get(value, value)
                out.append(Condition(facet["key"], i, facet.get("template", "{}").format(word), column))
                masks.append((values == value).to_numpy())
        else:
            edges, labels = facet["edges"], facet["names"]
            numeric = values.to_numpy(dtype=float)
            for i, label in enumerate(labels):
                out.append(Condition(facet["key"], i, label, column))
                masks.append((numeric >= edges[i]) & (numeric < edges[i + 1]))  # NaN is in no bin
    matrix = np.column_stack(masks) if masks else np.zeros((len(frame), 0), dtype=bool)
    return out, matrix


def bh(pvalues: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg adjusted p-values (q-values)."""
    n = len(pvalues)
    if n == 0:
        return pvalues
    order = np.argsort(pvalues)
    ranked = pvalues[order] * n / np.arange(1, n + 1)
    q = np.minimum.accumulate(ranked[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.minimum(q, 1.0)
    return out


def _seg_stats(m: np.ndarray, y: np.ndarray, p: np.ndarray) -> tuple[np.ndarray, ...]:
    """Per segment column of m: n, sum y, sum p, sum p(1-p)."""
    mf = m.astype(np.float64)
    return mf.sum(axis=0), mf.T @ y, mf.T @ p, mf.T @ (p * (1 - p))


def _logit(p: np.ndarray) -> np.ndarray:
    q = np.clip(p, *cfg("patterns.p_clip"))
    return np.log(q / (1 - q))


def fit_shift(p: np.ndarray, y: np.ndarray) -> float:
    """The logit shift d that makes sigmoid(logit p + d) match the observed rate (Newton steps)."""
    z, d = _logit(p), 0.0
    for _ in range(cfg("patterns.newton_steps")):
        q = expit(z + d)
        step = (y - q).sum() / max(float((q * (1 - q)).sum()), 1e-9)
        d += step
        if abs(step) < 1e-7:
            break
    return float(np.clip(d, -cfg("patterns.max_shift"), cfg("patterns.max_shift")))


def _binary_ll(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    q = np.clip(p, *cfg("patterns.p_clip"))
    return -(y * np.log(q) + (1 - y) * np.log(1 - q))


def _tests(frame: pd.DataFrame, conds: list[Condition], matrix: np.ndarray, min_n: int) -> pd.DataFrame:
    """Every single and pair segment x selection with at least min_n matches: n, rate, mean p, gap, z, p."""
    rows: list[pd.DataFrame] = []
    facet_of = np.array([c.facet for c in conds])
    c = len(conds)
    for _market, selection, pcol, ycol in SELECTIONS:
        y, p = frame[ycol].to_numpy(dtype=float), frame[pcol].to_numpy(dtype=float)
        blocks = [(-1, matrix)]
        if cfg("patterns.pairs"):
            blocks += [(a, matrix[:, [a]] & matrix[:, a + 1:]) for a in range(c - 1)]
        for a, block in blocks:
            n, sy, sp, var = _seg_stats(block, y, p)
            if a < 0:
                first, second = np.arange(c), np.full(c, -1)
            else:
                first, second = np.full(c - a - 1, a), np.arange(a + 1, c)
            keep = (n >= min_n) & (var > 0)
            if a >= 0:
                keep &= facet_of[second] != facet_of[a]
            if not keep.any():
                continue
            k = np.flatnonzero(keep)
            z = (sy[k] - sp[k]) / np.sqrt(var[k])
            rows.append(pd.DataFrame({"selection": selection, "a": first[k], "b": second[k], "n": n[k],
                                      "rate": sy[k] / n[k], "mean_p": sp[k] / n[k],
                                      "gap": (sy[k] - sp[k]) / n[k], "z": z, "pvalue": 2 * norm.sf(np.abs(z))}))
    if not rows:
        return pd.DataFrame(columns=["selection", "a", "b", "n", "rate", "mean_p", "gap", "z", "pvalue"])
    return pd.concat(rows, ignore_index=True)


@dataclass
class Finding:
    key: str
    market: str
    selection: str
    conditions: list[tuple[str, int]]
    labels: list[str]
    columns: list[str]
    discovery: dict[str, float]
    confirmation: dict[str, float] = field(default_factory=dict)
    confirmed: bool = False
    shift: float = 0.0

    def text(self) -> str:
        return describe(self)

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "market": self.market, "selection": self.selection,
                "conditions": [list(c) for c in self.conditions], "labels": self.labels, "columns": self.columns,
                "discovery": self.discovery, "confirmation": self.confirmation, "confirmed": self.confirmed,
                "shift": self.shift, "text": self.text()}


def describe(f: Finding) -> str:
    """Plain English, e.g. 'Ligue 2 · clear away favourite: the model over-rates an away win by 6.1 points
    (said 48%, happened 42%)'."""
    d = f.discovery
    said, happened = d["mean_p"] * 100, d["rate"] * 100
    word = "over-rates" if d["gap"] < 0 else "under-rates"
    return (f"{' · '.join(f.labels)}: the model {word} {SELECTION_WORDS[f.selection]} by "
            f"{abs(d['gap']) * 100:.1f} points (said {said:.0f}%, happened {happened:.0f}%)")


def _market_of(selection: str) -> str:
    return next(m for m, s, _p, _y in SELECTIONS if s == selection)


def _cols(selection: str) -> tuple[str, str]:
    return next((p, y) for _m, s, p, y in SELECTIONS if s == selection)


def _split(frame: pd.DataFrame, confirm_seasons: int) -> tuple[pd.DataFrame, pd.DataFrame, list[int], list[int]]:
    seasons = sorted(int(s) for s in frame["season"].unique())
    later = seasons[-confirm_seasons:] if len(seasons) > confirm_seasons else []
    earlier = [s for s in seasons if s not in later]
    return frame[frame["season"].isin(earlier)], frame[frame["season"].isin(later)], earlier, later


def mine(frame: pd.DataFrame) -> dict[str, Any]:
    """Find segments where the model is systematically wrong on the earlier seasons, and check them on
    the later ones. Returns {findings: [Finding], tests, seasons...}; only discovered findings are kept."""
    settings = cfg("patterns")
    disc, conf, earlier, later = _split(frame, settings["confirm_seasons"])
    result: dict[str, Any] = {"discovery_seasons": earlier, "confirm_seasons": later, "n_discovery": len(disc),
                              "n_confirm": len(conf), "tests": 0, "findings": []}
    if disc.empty:
        return result
    conds, matrix = conditions(disc)
    tests = _tests(disc, conds, matrix, settings["min_matches"])
    result["tests"] = int(len(tests))
    if tests.empty:
        return result
    tests["q"] = bh(tests["pvalue"].to_numpy())
    # a pair must say more than each of its halves (same direction, larger gap by pair_min_extra)
    singles = tests[tests["b"] < 0].set_index(["selection", "a"])["gap"]
    pairs = tests["b"] >= 0
    parent_a = singles.reindex(list(zip(tests["selection"], tests["a"], strict=True))).to_numpy()
    parent_b = singles.reindex(list(zip(tests["selection"], tests["b"], strict=True))).to_numpy()
    biggest = np.fmax(np.abs(np.nan_to_num(parent_a)), np.abs(np.nan_to_num(parent_b)))
    adds = ~pairs | (np.abs(tests["gap"]) >= biggest + settings["pair_min_extra"])
    found = tests[(tests["q"] <= settings["fdr"]) & (np.abs(tests["gap"]) >= settings["min_gap"]) & adds]
    found = found.sort_values("q").head(settings["max_findings"])

    conf_conds, conf_matrix = conditions(conf) if not conf.empty else ([], np.zeros((0, 0), dtype=bool))
    conf_index = {(c.facet, c.label): i for i, c in enumerate(conf_conds)}
    findings: list[Finding] = []
    confirm_p: list[float] = []
    for row in found.itertuples():
        idx = [int(row.a)] + ([int(row.b)] if row.b >= 0 else [])
        parts = [conds[i] for i in idx]
        pcol, ycol = _cols(row.selection)
        dmask = np.all(matrix[:, idx], axis=1)
        shift = fit_shift(disc[pcol].to_numpy(dtype=float)[dmask], disc[ycol].to_numpy(dtype=float)[dmask])
        key = f"{row.selection}|" + "&".join(f"{c.facet}={c.label}" for c in parts)
        finding = Finding(key=key, market=_market_of(row.selection), selection=row.selection,
                          conditions=[(c.facet, c.index) for c in parts], labels=[c.label for c in parts],
                          columns=sorted({c.column for c in parts}),
                          discovery={"n": int(row.n), "rate": float(row.rate), "mean_p": float(row.mean_p),
                                     "gap": float(row.gap), "z": float(row.z), "pvalue": float(row.pvalue),
                                     "q": float(row.q)}, shift=shift)
        cidx = [conf_index.get((c.facet, c.label)) for c in parts]
        one_sided = 1.0
        if not conf.empty and all(i is not None for i in cidx):
            cmask = np.all(conf_matrix[:, cidx], axis=1)
            n = int(cmask.sum())
            if n:
                y, p = conf[ycol].to_numpy(dtype=float)[cmask], conf[pcol].to_numpy(dtype=float)[cmask]
                var = float((p * (1 - p)).sum())
                z = float((y.sum() - p.sum()) / np.sqrt(var)) if var > 0 else 0.0
                shifted = expit(_logit(p) + shift)
                gain = float(_binary_ll(p, y).mean() - _binary_ll(shifted, y).mean())
                same = np.sign(z) == np.sign(row.gap)
                one_sided = float(norm.sf(abs(z))) if same else 1.0
                finding.confirmation = {"n": n, "rate": float(y.mean()), "mean_p": float(p.mean()),
                                        "gap": float(y.mean() - p.mean()), "z": z, "pvalue": one_sided,
                                        "ll_gain": gain}
        confirm_p.append(one_sided if finding.confirmation.get("n", 0) >= settings["min_confirm_matches"] else 1.0)
        findings.append(finding)
    q_confirm = bh(np.array(confirm_p)) if confirm_p else np.array([])
    for finding, q in zip(findings, q_confirm, strict=True):
        if finding.confirmation:
            finding.confirmation["q"] = float(q)
            finding.confirmed = bool(q <= settings["confirm_fdr"] and finding.confirmation["ll_gain"] > 0)
    result["findings"] = findings
    return result


# ----------------------------------------------------------------------------- corrector

def _classes(frame: pd.DataFrame, market: str) -> tuple[np.ndarray, np.ndarray]:
    """(log chances n x K, outcome class n) for a market; K = 3 for 1X2, else 2 (no / yes)."""
    if market == "1x2":
        p = frame[["p_home", "p_draw", "p_away"]].to_numpy(dtype=float)
        y = frame["y_1x2"].to_numpy()
    else:
        col, ycol = ("p_over25", "y_over25") if market == "ou25" else ("p_btts", "y_btts")
        q = frame[col].to_numpy(dtype=float)
        p = np.column_stack([1 - q, q])
        y = frame[ycol].to_numpy() if ycol in frame else np.full(len(frame), np.nan)
    p = np.clip(p, *cfg("patterns.p_clip"))
    return np.log(p / p.sum(axis=1, keepdims=True)), y


def _class_of(selection: str) -> int:
    market = _market_of(selection)
    return MARKETS[market].index(selection)


def _design(frame: pd.DataFrame, patterns: list[dict[str, Any]]) -> np.ndarray:
    if not patterns:
        return np.zeros((len(frame), 0))
    conds, matrix = conditions(frame)
    where = {(c.facet, c.label): i for i, c in enumerate(conds)}
    cols = []
    for pat in patterns:
        idx = [where.get((facet, label)) for (facet, _i), label in zip(pat["conditions"], pat["labels"], strict=True)]
        cols.append(np.all(matrix[:, idx], axis=1) if all(i is not None for i in idx) else np.zeros(len(frame), bool))
    return np.column_stack(cols).astype(float)


def _intercept_classes(market: str) -> list[int]:
    return [0, 2] if market == "1x2" else [1]  # the draw / "no" class is the reference


def fit_corrector(frame: pd.DataFrame, patterns: list[dict[str, Any]], market: str) -> dict[str, Any]:
    """MAP fit of the softmax corrector for one market. `patterns` are finding dicts for this market."""
    settings = cfg("patterns.corrector")
    logp, y = _classes(frame, market)
    ok = ~np.isnan(y.astype(float))
    logp, y = logp[ok], y[ok].astype(int)
    x = _design(frame.loc[ok], patterns)
    cls = np.array([_class_of(p["selection"]) for p in patterns], dtype=int)
    k, j = logp.shape[1], x.shape[1]
    icls = _intercept_classes(market)
    onehot = np.eye(k)[y]

    def unpack(theta: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        c = np.zeros(k)
        c[icls] = theta[1:1 + len(icls)]
        return float(theta[0]), c, theta[1 + len(icls):]

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        s, c, w = unpack(theta)
        eta = s * logp + c
        if j:
            np.add.at(eta.T, cls, (x * w).T)
        r = softmax(eta, axis=1) - onehot
        value = -float(np.sum(log_softmax(eta, axis=1) * onehot))
        value += (s - 1) ** 2 / (2 * settings["slope_sd"] ** 2) + float(np.sum(c ** 2)) / (2 * settings["intercept_sd"] ** 2)
        value += float(np.sum(w ** 2)) / (2 * settings["pattern_sd"] ** 2)
        grad = [float(np.sum(r * logp)) + (s - 1) / settings["slope_sd"] ** 2]
        grad += [float(r[:, i].sum()) + c[i] / settings["intercept_sd"] ** 2 for i in icls]
        grad_w = (x * r[:, cls]).sum(axis=0) + w / settings["pattern_sd"] ** 2 if j else np.zeros(0)
        return value, np.concatenate([grad, grad_w])

    start = np.concatenate([[1.0], np.zeros(len(icls)), np.zeros(j)])
    result = minimize(objective, start, jac=True, method="L-BFGS-B")
    s, c, w = unpack(result.x)
    return {"market": market, "slope": s, "intercepts": c.tolist(), "n": int(len(y)),
            "patterns": [{"key": p["key"], "selection": p["selection"], "conditions": p["conditions"],
                          "labels": p["labels"], "weight": float(wi)} for p, wi in zip(patterns, w, strict=True)]}


def apply_corrector(params: dict[str, Any], frame: pd.DataFrame, drop: int | None = None) -> np.ndarray:
    """Corrected class probabilities (n x K) for one market; `drop` leaves one pattern out (its effect)."""
    logp, _ = _classes(frame, params["market"])
    patterns = params["patterns"]
    eta = params["slope"] * logp + np.array(params["intercepts"])
    if patterns:
        x = _design(frame, patterns)
        for i, pat in enumerate(patterns):
            if i != drop:
                eta[:, _class_of(pat["selection"])] += pat["weight"] * x[:, i]
    return softmax(eta, axis=1)


def corrected_frame(correctors: dict[str, dict[str, Any]], frame: pd.DataFrame,
                    markets: list[str] | None = None) -> pd.DataFrame:
    """A copy of the frame's prediction columns with the correctors applied (only `markets`, default all)."""
    out = frame[["match_id", *PROB_COLUMNS]].copy()
    for market, params in correctors.items():
        if markets is not None and market not in markets:
            continue
        probs = apply_corrector(params, frame)
        if market == "1x2":
            out[["p_home", "p_draw", "p_away"]] = probs
        else:
            out["p_over25" if market == "ou25" else "p_btts"] = probs[:, 1]
    return out


def matched_patterns(params: dict[str, Any], frame: pd.DataFrame) -> list[list[dict[str, Any]]]:
    """Per row: the corrector's patterns that apply, each with its effect on its selection's chance."""
    patterns = params["patterns"]
    out: list[list[dict[str, Any]]] = [[] for _ in range(len(frame))]
    if not patterns or frame.empty:
        return out
    x = _design(frame, patterns)
    full = apply_corrector(params, frame)
    for i, pat in enumerate(patterns):
        rows = np.flatnonzero(x[:, i] > 0)
        if not len(rows):
            continue
        k = _class_of(pat["selection"])
        without = apply_corrector(params, frame.iloc[rows], drop=i)
        for r, row in enumerate(rows):
            out[row].append({"key": pat["key"], "selection": pat["selection"], "weight": pat["weight"],
                             "effect": float(full[row, k] - without[r, k])})
    return out


# ----------------------------------------------------------------------------- scoring

def market_logloss(frame: pd.DataFrame, market: str) -> np.ndarray:
    logp, y = _classes(frame, market)
    ok = ~np.isnan(y.astype(float))
    return -logp[ok][np.arange(int(ok.sum())), y[ok].astype(int)]


def calibration_error(frame: pd.DataFrame, market: str) -> float:
    """Expected calibration error (mean |happened - said| over equal-width bins, weighted by matches),
    averaged over the market's selections (1X2: home, draw, away; others: the 'yes' side)."""
    bins = cfg("patterns.calibration_bins")
    logp, y = _classes(frame, market)
    ok = ~np.isnan(y.astype(float))
    p, y = np.exp(logp[ok]), y[ok].astype(int)
    classes = range(p.shape[1]) if market == "1x2" else [1]
    errors = []
    for k in classes:
        pk, yk = p[:, k], (y == k).astype(float)
        which = np.minimum((pk * bins).astype(int), bins - 1)
        total = np.bincount(which, minlength=bins)
        said = np.bincount(which, weights=pk, minlength=bins)
        hit = np.bincount(which, weights=yk, minlength=bins)
        errors.append(float(np.abs(hit - said).sum() / max(len(pk), 1)))
    return float(np.mean(errors))


def confirmed_by_market(findings: list[Finding]) -> dict[str, list[dict[str, Any]]]:
    """The confirmed findings as corrector inputs, per market (strongest confirmation first, capped)."""
    cap = cfg("patterns.corrector.max_patterns")
    out: dict[str, list[dict[str, Any]]] = {m: [] for m in MARKETS}
    for f in sorted((f for f in findings if f.confirmed), key=lambda f: -f.confirmation.get("ll_gain", 0) * f.confirmation.get("n", 0)):
        if len(out[f.market]) < cap:
            out[f.market].append(f.as_dict())
    return out


def walk_forward(frame: pd.DataFrame, progress=None) -> dict[str, Any]:
    """Honest test of the whole loop: for each of the latest patterns.eval_seasons seasons, mine patterns and
    fit the corrector on earlier seasons only, then score the raw and corrected chances on that season."""
    settings = cfg("patterns")
    seasons = sorted(int(s) for s, n in frame["season"].value_counts().items() if n >= settings["eval_min_matches"])
    tested = seasons[-settings["eval_seasons"]:]
    per_season: list[dict[str, Any]] = []
    raw_parts: list[pd.DataFrame] = []
    corrected_parts: list[pd.DataFrame] = []
    for season in tested:
        train, test = frame[frame["season"] < season], frame[frame["season"] == season]
        if train["season"].nunique() <= settings["confirm_seasons"] or test.empty:
            continue
        if progress:
            progress(f"walk-forward: patterns from seasons before {season}, scored on {season}")
        mined = mine(train)
        inputs = confirmed_by_market(mined["findings"])
        correctors = {m: fit_corrector(train, inputs[m], m) for m in MARKETS}
        fixed = test.copy()
        fixed[list(PROB_COLUMNS)] = corrected_frame(correctors, test)[list(PROB_COLUMNS)].to_numpy()
        entry: dict[str, Any] = {"season": season, "n": int(len(test)),
                                 "confirmed": {m: len(v) for m, v in inputs.items()}, "markets": {}}
        for market in MARKETS:
            entry["markets"][market] = {"raw": float(market_logloss(test, market).mean()),
                                        "corrected": float(market_logloss(fixed, market).mean())}
        per_season.append(entry)
        raw_parts.append(test)
        corrected_parts.append(fixed)
    out: dict[str, Any] = {"seasons": per_season, "markets": {}}
    if not raw_parts:
        return out
    raw, fixed = pd.concat(raw_parts), pd.concat(corrected_parts)
    for market in MARKETS:
        before, after = market_logloss(raw, market), market_logloss(fixed, market)
        out["markets"][market] = {
            "n": int(len(before)), "logloss_raw": float(before.mean()), "logloss_corrected": float(after.mean()),
            "gain": float(before.mean() - after.mean()),
            "ece_raw": calibration_error(raw, market), "ece_corrected": calibration_error(fixed, market),
            "seasons_better": int(sum(s["markets"][market]["corrected"] < s["markets"][market]["raw"] for s in per_season)),
            "seasons": len(per_season)}
    return out


def decide(evaluation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per market: adopt the corrector only if it beat the raw model on the held-out seasons."""
    rules = cfg("patterns.adopt")
    out = {}
    for market in MARKETS:
        e = (evaluation.get("markets") or {}).get(market)
        if not e:
            out[market] = {"adopt": False, "why": "not enough seasons to test on"}
            continue
        reasons = []
        if e["gain"] < rules["min_gain"]:
            reasons.append(f"log loss gain {e['gain']:+.5f} is below the {rules['min_gain']} bar")
        if e["ece_corrected"] > e["ece_raw"] + rules["max_calibration_worse"]:
            reasons.append(f"calibration got worse ({e['ece_raw']:.4f} -> {e['ece_corrected']:.4f})")
        if e["seasons_better"] < min(rules["min_seasons_better"], e["seasons"]):
            reasons.append(f"better in only {e['seasons_better']} of {e['seasons']} seasons")
        adopt = not reasons
        out[market] = {"adopt": adopt, "why": (f"lowers held-out log loss by {e['gain']:.5f} "
                                               f"({e['logloss_raw']:.5f} -> {e['logloss_corrected']:.5f}), better in "
                                               f"{e['seasons_better']} of {e['seasons']} seasons") if adopt
                       else "; ".join(reasons)}
    return out
