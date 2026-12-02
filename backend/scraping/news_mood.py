"""A team's news mood from many sources, without letting one source decide it.

Used everywhere a mood is shown or learned from (Team news page, match analysis, model features):
  * each article's weight (1, or 1/2 for a story about two clubs) is scaled by its source's kind
    ([news.source_kinds] mood_weight: fan sites and blogs lean towards their club, so they count less);
  * a source's articles about one team count at most news.balance.max_articles_per_source articles'
    worth in total (nine ESPN stories count as three), so a prolific source can't outvote the rest.
Volume and injury stories are plain counts (every article counts once); only the mood is balanced.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from functools import lru_cache

from backend.core.settings import cfg


@lru_cache(maxsize=1)
def _kind_of() -> dict[str, str]:
    from backend.scraping.news_loader import news_sources

    return {s["name"]: s.get("kind") or "news" for s in news_sources()}


def kind_of(source: str) -> str:
    return _kind_of().get(source, "news")


def mood_weight(source: str) -> float:
    kinds = cfg("news.source_kinds")
    return float(kinds.get(kind_of(source), kinds["news"])["mood_weight"])


def balanced_mood(rows: Iterable[tuple[str, float, float, float]]) -> dict[str, float | int | None]:
    """rows: (source, weight, sentiment, injury 0/1) for one team's articles in a window.
    -> volume (sum of weights), sentiment (balanced, None if no weight), injury (weighted count), sources."""
    cap = cfg("news.balance.max_articles_per_source")
    by_source: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    for source, weight, sentiment, injury in rows:
        by_source[source].append((float(weight), float(sentiment), float(injury)))
    volume = injury_total = mood_sum = mood_weight_sum = 0.0
    for source, items in by_source.items():
        total = sum(w for w, _, _ in items)
        scale = min(1.0, cap / total) if total > 0 else 0.0
        kind = mood_weight(source)
        for w, s, i in items:
            volume += w
            injury_total += w * i
            mood_sum += w * scale * kind * s
            mood_weight_sum += w * scale * kind
    return {"volume": volume, "sentiment": mood_sum / mood_weight_sum if mood_weight_sum > 0 else None,
            "injury": injury_total, "sources": len(by_source)}
