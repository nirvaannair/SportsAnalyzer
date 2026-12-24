"""The most important rule: prediction models never learn from bookmaker odds (README §5.0).

Two checks:
1. Static: no source file in backend/models mentions the odds table, the odds ORM class,
   or the evaluation package (the only place prices are allowed).
2. Runtime: the model data whitelist rejects anything odds-like.
"""

import ast
import re
from pathlib import Path

import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models.data import ALLOWED_COLUMNS, OddsLeakError, assert_odds_free
from backend.models.dixon_coles import DixonColesModel
from backend.models.elo import pre_match_ratings

MODELS_DIR = Path(__file__).resolve().parents[1] / "backend" / "models"
FORBIDDEN_NAMES = {"OddsQuote", "odds_quotes", "load_prices", "StakeOutcome", "stake_outcomes"}
FORBIDDEN_MODULES = ("backend.evaluation", "backend.pipeline", "backend.ingestion", "backend.execution",
                     "backend.collector.odds_api")


def _model_sources():
    files = sorted(MODELS_DIR.glob("*.py"))
    assert files, "no model source files found"
    return files


@pytest.mark.parametrize("path", _model_sources(), ids=lambda p: p.name)
def test_model_code_never_touches_odds(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.Attribute):
            name = node.id if isinstance(node, ast.Name) else node.attr
            assert name not in FORBIDDEN_NAMES, f"{path.name} uses {name}"
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_MODULES), f"{path.name} imports {node.module}"
            assert all(alias.name not in FORBIDDEN_NAMES for alias in node.names), f"{path.name} imports odds"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "odds_quotes" not in node.value, f"{path.name} references the odds table"


@pytest.mark.parametrize("column", ["b365_home", "avg_price", "implied_home", "market_prob", "closing_line",
                                    "pinnacle_draw", "odds_home", "bookmaker_margin"])
def test_odds_like_columns_are_rejected(column: str) -> None:
    with pytest.raises(OddsLeakError):
        assert_odds_free([*sorted(ALLOWED_COLUMNS), column])


def test_unknown_columns_are_rejected() -> None:
    with pytest.raises(OddsLeakError):
        assert_odds_free(["match_id", "something_new"])


def test_models_refuse_frames_with_odds() -> None:
    frame = pd.DataFrame({"match_id": [1], "date": [pd.Timestamp("2024-01-01")], "avg_home_price": [2.1]})
    with pytest.raises(OddsLeakError):
        pre_match_ratings(frame)
    with pytest.raises(OddsLeakError):
        DixonColesModel().fit(frame, as_of=pd.Timestamp("2024-02-01"))


# ----------------------------------------------------------------------------- code review M11: wider checks

ROOT = MODELS_DIR.parents[1]
# Model inputs loaded outside backend/models: (file, function) pairs scanned like model code.
INPUT_LOADERS = (("backend/collector/clubelo.py", "load_ratings"), ("backend/collector/fdorg_matches.py", "load_europe"))
ODDS_WORDS = re.compile(r"odd|price|implied|market|bookmaker|b365|pinnacle|closing|margin|predictions|bet", re.I)


def _check(tree: ast.AST, where: str) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.Attribute):
            name = node.id if isinstance(node, ast.Name) else node.attr
            assert name not in FORBIDDEN_NAMES, f"{where} uses {name}"
        if isinstance(node, ast.Import):  # `import backend.evaluation` too, not only `from ... import`
            for alias in node.names:
                assert not alias.name.startswith(FORBIDDEN_MODULES), f"{where} imports {alias.name}"
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(FORBIDDEN_MODULES), f"{where} imports {node.module}"
            assert all(alias.name not in FORBIDDEN_NAMES for alias in node.names), f"{where} imports odds"
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for table in ("odds_quotes", "stake_outcomes", "odds_api"):
                assert table not in node.value, f"{where} references {table}"


def _loader_functions():
    for file, function in INPUT_LOADERS:
        tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
        found = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef) and n.name == function]
        assert found, f"{function} not found in {file}"
        yield f"{file}:{function}", found[0]


@pytest.mark.parametrize("path", _model_sources(), ids=lambda p: p.name)
def test_model_code_imports_no_odds_module_in_any_form(path: Path) -> None:
    _check(ast.parse(path.read_text(encoding="utf-8")), path.name)


def test_input_loaders_outside_models_never_touch_odds() -> None:
    for where, function in _loader_functions():
        _check(function, where)


def _raw_endpoints(tree: ast.AST) -> set[str]:
    """Endpoints compared with RawProviderObservation.endpoint in this code."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute) and node.left.attr == "endpoint":
            if isinstance(node.left.value, ast.Name) and node.left.value.id == "RawProviderObservation":
                found |= {c.value for c in node.comparators if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    return found


def test_raw_provider_answers_read_by_models_are_allow_listed() -> None:
    """Raw answers of every provider share one table (The Odds API's too): model code may read only the endpoints
    in features.raw_input_endpoints, none of them about odds, predictions or bets."""
    allowed = set(cfg("features.raw_input_endpoints"))
    assert not any(ODDS_WORDS.search(e) for e in allowed)
    used = set()
    for path in _model_sources():
        used |= _raw_endpoints(ast.parse(path.read_text(encoding="utf-8")))
    for _, function in _loader_functions():
        used |= _raw_endpoints(function)
    assert used, "the scan found no raw reads: the check is broken"
    assert used <= allowed, f"model code reads raw endpoints that aren't allow-listed: {sorted(used - allowed)}"


def test_stat_names_used_as_inputs_are_not_odds() -> None:
    chances = cfg("features.chances.stats")
    for name in (*cfg("features.af_stats.stats"), *cfg("features.af_stats.stats").values(), *cfg("features.team_stats"),
                 *cfg("features.bz_stats.stats"), *cfg("features.bz_stats.stats").values(),
                 *chances, *(stat for names in chances.values() for stat in names), *cfg("features.created_ratings")):
        assert not ODDS_WORDS.search(str(name)), name


def test_build_features_returns_only_declared_columns() -> None:
    from backend.models.features import FEATURE_COLUMNS, ID_COLUMNS, TARGET_COLUMNS, build_features
    from tests.test_ml import two_leagues

    feats = build_features(two_leagues(2))
    assert set(feats.columns) == {*FEATURE_COLUMNS, *TARGET_COLUMNS, *ID_COLUMNS}


# ----------------------------------------------------------------------------- model review ML 15: fitting code
# outside backend/models. Everything that fits or applies something that changes a probability is scanned like model
# code, and must not name a price at all.

FITTING_FUNCTIONS = {
    "backend/training.py": ("select_feature_groups", "live_coverage", "group_coverage", "save_live_features",
                            "ml_live_predictions"),
    "backend/forward.py": ("apply_temperature", "fit_temperature", "judge_temperature", "calibrate",
                           "untemper_1x2", "run_temperature", "calibrate_predictions"),
    "backend/evaluation/picks.py": ("logit", "fit_map", "fit_all", "apply_frame", "corrected", "cross_validate", "judge",
                                    "_params"),
    "backend/patterns.py": ("load_predictions", "build_all_features", "live_feature_groups", "with_corrected",
                            "apply_live"),
}
PRICE_WORDS = re.compile(r"price|odds", re.I)


def _functions(file: str, names: tuple[str, ...]):
    tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
    found = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)}
    for name in names:
        assert name in found, f"{name} not found in {file}: update FITTING_FUNCTIONS"
        yield f"{file}:{name}", found[name]


@pytest.mark.parametrize("file", sorted(FITTING_FUNCTIONS))
def test_fitting_code_outside_models_never_touches_prices(file: str) -> None:
    for where, function in _functions(file, FITTING_FUNCTIONS[file]):
        _check(function, where)
        for node in ast.walk(function):
            if isinstance(node, ast.Name | ast.Attribute | ast.arg):
                name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) \
                    else node.arg
                assert not PRICE_WORDS.search(name), f"{where} uses {name}"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not PRICE_WORDS.search(node.value), f"{where} names {node.value!r}"


def test_training_passes_prices_only_to_the_report() -> None:
    """_train reads prices for the simulated-bets report: the loaded prices may go nowhere but evaluate()."""
    (_, train), = _functions("backend/training.py", ("_train",))
    holders = {t.id for node in ast.walk(train) if isinstance(node, ast.Assign)
               and any(isinstance(c, ast.Call) and getattr(c.func, "id", None) == "load_prices"
                       for c in ast.walk(node.value)) for t in node.targets if isinstance(t, ast.Name)}
    assert holders == {"prices"}, holders
    allowed = {id(arg) for node in ast.walk(train) if isinstance(node, ast.Call)
               and getattr(node.func, "id", None) == "evaluate" for arg in node.args}
    for node in ast.walk(train):
        if isinstance(node, ast.Name) and node.id in holders and isinstance(node.ctx, ast.Load):
            assert id(node) in allowed, f"_train line {node.lineno} uses prices outside evaluate()"
