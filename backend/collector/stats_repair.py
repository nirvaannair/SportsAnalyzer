"""Put back team stats that a later write wiped, from the providers' answers we keep.

team_match_stats holds one row per club per match, shared by ESPN (unprefixed keys), API-Football (af_) and Bzzoiro
(bz_). Until 2026-12-10 the ESPN scraper replaced the whole row when it stored a match again, which erased the other
providers' stats: 97 matches of 2026/27 (most of the weekend of 4-7 December) and about 540 older ones, so the live
af_stats inputs were missing teams' latest match. The writer now merges (backend/scraping/loaders.py). Every raw
answer is still in raw_provider_observations, so the stats are rebuilt from them: only the answers whose match has
no stats of that provider, oldest first, through the same code that stored them the first time.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import RawProviderObservation

_HAS_PREFIX = """EXISTS (SELECT 1 FROM team_match_stats t, jsonb_object_keys(t.stats) k
                         WHERE t.match_id = p.canonical_id AND k LIKE :prefix)"""

_AF_ANSWERS = f"""
    SELECT o.id FROM raw_provider_observations o
    WHERE o.provider_name = 'api_football' AND o.endpoint = 'fixtures' AND o.request_parameters ? 'ids'
      AND o.status IN ('stored', 'success')
      AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(COALESCE(o.payload->'response', '[]'::jsonb)) item
        JOIN provider_entity_mappings p ON p.provider_name = 'api_football' AND p.entity_type = 'match'
             AND p.provider_entity_id = item->'fixture'->>'id'
        WHERE jsonb_array_length(COALESCE(item->'statistics', '[]'::jsonb)) > 0 AND NOT {_HAS_PREFIX})
    ORDER BY o.received_at"""

_BZ_ANSWERS = f"""
    SELECT o.id, split_part(o.endpoint, '/', 4) FROM raw_provider_observations o
    JOIN provider_entity_mappings p ON p.provider_name = 'bzzoiro' AND p.entity_type = 'match'
         AND p.provider_entity_id = split_part(o.endpoint, '/', 4)
    WHERE o.provider_name = 'bzzoiro' AND o.endpoint LIKE 'api/v2/events/%/stats/'
      AND o.status IN ('stored', 'success') AND NOT {_HAS_PREFIX}
    ORDER BY o.received_at"""


async def restore_wiped_stats(session: AsyncSession) -> dict[str, Any]:
    """Re-store API-Football and Bzzoiro team stats for matches whose row lost them. Returns what it did."""
    from backend.collector import bzzoiro
    from backend.collector.af_details import store_details

    out = {"af_answers": 0, "af_team_rows": 0, "bz_answers": 0, "bz_team_rows": 0}
    for (raw_id,) in (await session.execute(text(_AF_ANSWERS), {"prefix": "af\\_%"})).all():
        row = await session.get(RawProviderObservation, raw_id)
        counts = await store_details(session, row.payload)
        out["af_answers"] += 1
        out["af_team_rows"] += counts["team_stats"]
    for raw_id, event_id in (await session.execute(text(_BZ_ANSWERS), {"prefix": "bz\\_%"})).all():
        row = await session.get(RawProviderObservation, raw_id)
        out["bz_team_rows"] += await bzzoiro.store_stats(session, int(event_id), row.payload)
        out["bz_answers"] += 1
    await session.flush()
    return out
