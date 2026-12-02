"""Which players a news article names, and what it says about their availability.

An article is linked to teams first (backend/scraping/news_loader.py); then the current squads of
those teams are searched for in its headline and summary:
  * a player matches on his full name, or on his surname alone when no team-mate shares it and it is
    long enough (news.availability.min_surname_length). Names are compared without accents but WITH
    capitals, so "Rice" matches Declan Rice but "rice" does not;
  * his status is the availability phrase nearest to his name in the same sentence, within
    news.availability.max_gap_chars characters: "out" (ruled out, injured, suspended...), "doubt"
    (doubtful, fitness test...) or "back" (returns, fit again...). Phrases come from settings per
    language ([news.availability.<language>]); a longer phrase beats a shorter one inside it, so
    "could miss" is a doubt, not "miss" (out). A phrase AFTER the name may span a list ("Saka,
    Odegaard and Rice ruled out"); a phrase BEFORE the name only counts without a comma, colon or dash
    in between ("...Samba, injured and unavailable, Belazzoug has signed" leaves Belazzoug alone).
    `ignore` phrases ("injury time", Italian "il ko con..." = a defeat) mean nothing and block a match.
    No phrase nearby = mentioned, no status.
Transparent rules, not a black box: what was found is stored per article and shown in the match
analysis with the headline it came from.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from backend.core.settings import cfg

STATUSES: tuple[str, ...] = ("out", "doubt", "back")
IGNORE = "ignore"  # a phrase that looks like a status but isn't one
_SENTENCE = re.compile(r"[.!?\n|•;]+\s*")
_CLAUSE_BREAK = re.compile(r"[,;:()\u2013\u2014]| - ")


def fold(text: str) -> str:
    """Accents removed, case kept: 'Martínez' -> 'Martinez', 'Ødegaard' -> 'Odegaard'."""
    text = (text or "").replace("ø", "o").replace("Ø", "O").replace("ß", "ss").replace("ł", "l").replace("Ł", "L")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def status_phrases(language: str) -> dict[str, tuple[str, ...]]:
    """status -> phrases for this language (English when the language has no list)."""
    try:
        table = cfg(f"news.availability.{language or 'en'}")
    except KeyError:
        table = cfg("news.availability.en")
    return {status: tuple(fold(p).lower() for p in table.get(status, [])) for status in (*STATUSES, IGNORE)}


def find_statuses(text: str, language: str) -> list[tuple[int, int, str]]:
    """(start, end, status) of every availability phrase in `text` (already folded), longest first wins."""
    lowered = text.lower()
    hits = []
    for status, phrases in status_phrases(language).items():
        for phrase in phrases:
            for m in re.finditer(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", lowered):
                hits.append((m.start(), m.end(), status))
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    kept: list[tuple[int, int, str]] = []
    for start, end, status in hits:  # drop phrases inside a longer one ("miss" inside "could miss")
        if all(end <= s or start >= e for s, e, _ in kept):
            kept.append((start, end, status))
    return sorted(kept)


@dataclass(frozen=True)
class Found:
    player_id: int
    team_id: int
    name: str
    status: str | None


def name_forms(squad: dict[int, str]) -> dict[int, list[str]]:
    """player id -> the (folded) forms to search for: full name, and the surname when it is safe."""
    min_len = cfg("news.availability.min_surname_length")
    folded = {pid: fold(name).strip() for pid, name in squad.items() if name and name.strip()}
    surnames: dict[str, int] = {}
    for name in folded.values():
        parts = name.split()
        if len(parts) > 1:
            surnames[parts[-1]] = surnames.get(parts[-1], 0) + 1
    forms: dict[int, list[str]] = {}
    for pid, name in folded.items():
        parts = name.split()
        options = [name] if len(name) >= min_len else []
        if len(parts) > 1 and len(parts[-1]) >= min_len and surnames.get(parts[-1]) == 1:
            options.append(parts[-1])
        if options:
            forms[pid] = options
    return forms


def players_in_text(headline: str, summary: str | None, squads: dict[int, dict[int, str]],
                    language: str = "en") -> list[Found]:
    """Players of `squads` ({team id: {player id: name}}) named in the article, with their status."""
    text = fold(f"{headline or ''}. {summary or ''}")
    gap = cfg("news.availability.max_gap_chars")
    found: dict[int, tuple[int, Found]] = {}  # player -> (distance to status, result)
    for sentence in _SENTENCE.split(text):
        if not sentence.strip():
            continue
        statuses = find_statuses(sentence, language)
        for team_id, squad in squads.items():
            for pid, forms in name_forms(squad).items():
                for form in forms:
                    for m in re.finditer(r"(?<!\w)" + re.escape(form) + r"(?!\w)", sentence):
                        best: tuple[int, str | None] = (gap + 1, None)
                        for s, e, status in statuses:
                            if s >= m.end():
                                distance = s - m.end()
                            elif e <= m.start() and not _CLAUSE_BREAK.search(sentence[e:m.start()]):
                                distance = m.start() - e
                            else:
                                continue
                            if distance <= gap and distance < best[0]:
                                best = (distance, None if status == IGNORE else status)
                        previous = found.get(pid)
                        if previous is None or best[0] < previous[0]:
                            found[pid] = (best[0], Found(pid, team_id, squad[pid], best[1]))
    return [f for _, f in sorted(found.values(), key=lambda v: v[1].name)]
