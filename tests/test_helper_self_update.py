"""The Stake helper updates itself: the app tells it the version on disk (extension/manifest.json)."""

import json

from backend.api import routes_stake
from backend.core.config import PROJECT_ROOT


def test_latest_version_is_the_manifest_on_disk() -> None:
    manifest = json.loads((PROJECT_ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert routes_stake.helper_latest_version() == manifest["version"]
    content = (PROJECT_ROOT / "extension" / "content.js").read_text(encoding="utf-8")
    assert f"const VERSION = '{manifest['version']}';" in content  # bump both together


def test_outdated_compares_numerically() -> None:
    assert routes_stake.helper_outdated("0.1.6", "0.1.8")
    assert routes_stake.helper_outdated("0.1.9", "0.1.10")  # not a string comparison
    assert not routes_stake.helper_outdated("0.1.8", "0.1.8")
    assert not routes_stake.helper_outdated("0.2.0", "0.1.9")
    assert not routes_stake.helper_outdated(None, "0.1.8") and not routes_stake.helper_outdated("0.1.8", None)


def test_heartbeat_flags_carry_the_update(settings_override) -> None:
    flags = routes_stake._self_update_flags()
    assert flags["latest_version"] == routes_stake.helper_latest_version()
    assert flags["update_reload_seconds"] > 0 and flags["update_retry_minutes"] > 0
    settings_override({"stake": {"helper_self_update": False}})
    assert routes_stake._self_update_flags() == {"latest_version": None}
