"""Plain-English page fixes (2026-12-03): data coverage before keeping an input group, default model."""

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.models.features import FEATURE_GROUPS
from backend.training import group_coverage


def _feats(seasons: list[int], with_news: list[bool]) -> pd.DataFrame:
    n = len(seasons)
    frame = pd.DataFrame({
        "match_id": range(n), "season": seasons, "status": "finished", "y_1x2": 0,
        # well past the warm-up period, so every row counts as a training row
        "date": pd.Timestamp("2015-01-01") + pd.to_timedelta(np.arange(n) * 400, unit="D"),
    })
    for column in FEATURE_GROUPS["news"]:
        frame[column] = np.nan
    column = FEATURE_GROUPS["news"][0]
    frame.loc[with_news, column] = 1.0
    return frame


def test_coverage_counts_only_tested_seasons() -> None:
    # first row is inside the warm-up; of the rows from 2024 on, one in four has news
    feats = _feats([2020, 2021, 2024, 2024, 2025, 2025], [False, True, True, False, False, False])
    assert group_coverage(feats, "news", 2024) == 0.25
    assert group_coverage(feats, "news", 2030) == 0.0


def test_mostly_blank_group_is_below_the_minimum() -> None:
    # like news before this season: under 1% of matches had any
    flags = [i < 1 for i in range(200)]
    feats = _feats([2024] * 200, flags)
    assert group_coverage(feats, "news", 2024) < cfg("training.auto_select_min_coverage")


def test_default_model_is_a_trained_family() -> None:
    from backend.models.ml import ML_MODELS

    default = cfg("strategies.default_model")
    assert default in {"elo", "dixon_coles", "blend", "ml_ensemble"} or any(default.startswith(m) for m in ML_MODELS)
