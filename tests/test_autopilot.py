"""Autopilot log: plain reasons per strategy, and the history is capped."""

from __future__ import annotations

from backend.autopilot import LOG_KEY, _reason, record
from backend.database.models import AppSetting


def test_reasons_are_plain() -> None:
    assert "Switched off" in _reason({"skipped": "disabled"})
    assert _reason({"created": 1}) == "Made 1 bet."
    assert _reason({"created": 0, "notes": ["daily limit reached"], "candidates": 4}) == "No bet: daily limit reached."
    assert "filters" in _reason({"created": 0, "notes": [], "candidates": 0})
    # skipped Stake prices are a side note after the real reason
    text = _reason({"created": 0, "notes": ["waiting for bet #16 to finish"], "candidates": 0,
                    "skipped_prices": "5 Stake prices skipped: closed (5)"})
    assert text.startswith("No bet: waiting for bet #16") and text.endswith("(Also: 5 Stake prices skipped: closed (5).)")


async def test_record_keeps_newest_first_and_caps(db_session, settings_override) -> None:
    settings_override({"autopilot": {"history_cycles": 2}})
    for n in range(3):
        report = {"settled": n, "strategies": {"S": {"id": 1, "mode": "auto", "enabled": True, "created": 0,
                                                     "analysed": 10, "priced": 5, "candidates": 0,
                                                     "notes": [], "decisions": []}}}
        await record(db_session, report, "automation")
    await db_session.flush()
    log = (await db_session.get(AppSetting, LOG_KEY)).value
    assert [e["settled"] for e in log] == [2, 1]
    assert log[0]["strategies"][0]["analysed"] == 10
