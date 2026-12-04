"""Self-healing automation: a training run killed by a restart must not block retraining for ever."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from backend.automation import retry_wait
from backend.core.settings import cfg


def _run(status: str, minutes_ago: float) -> SimpleNamespace:
    at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return SimpleNamespace(status=status, finished_at=at, created_at=at)


def test_no_failure_no_wait() -> None:
    assert retry_wait([_run("finished", 5)], 7) is None
    assert retry_wait([], 7) is None


def test_one_failure_waits_then_retries() -> None:
    base = cfg("training.retry_after_failed_minutes")
    waiting = retry_wait([_run("failed", base / 2), _run("finished", 10_000)], 7)
    assert waiting is not None and waiting > datetime.now(UTC)
    assert retry_wait([_run("failed", base + 1), _run("finished", 10_000)], 7) is None  # wait over: start again


def test_failures_in_a_row_back_off_up_to_the_retrain_interval() -> None:
    base = cfg("training.retry_after_failed_minutes")
    runs = [_run("failed", base * 3), _run("failed", base * 4), _run("failed", base * 5)]
    assert retry_wait(runs, 7) is not None  # third failure in a row: wait 4 x base, only 3 x base passed
    many = [_run("failed", 7 * 24 * 60 + 1)] + [_run("failed", 8 * 24 * 60)] * 30
    assert retry_wait(many, 7) is None  # never waits longer than retrain_every_days


def test_settings_survive_the_file_being_replaced(monkeypatch, tmp_path) -> None:
    """A git pull can remove settings.toml for a moment; a running process keeps its last good settings."""
    from backend.core import settings as s

    good = s.settings()
    missing = tmp_path / "gone.toml"
    monkeypatch.setattr(s, "BASE_FILE", missing)
    monkeypatch.setattr(s, "_cache", {"stamp": ("changed",), "data": good})
    assert s.cfg("training.retry_after_failed_minutes") == good["training"]["retry_after_failed_minutes"]
    half = tmp_path / "half.toml"
    half.write_text("[training\nretry =", encoding="utf-8")
    monkeypatch.setattr(s, "BASE_FILE", half)
    assert s.settings() is good
    monkeypatch.setattr(s, "_cache", {"stamp": None, "data": None})
    monkeypatch.setattr(s, "BASE_FILE", missing)
    try:
        s.settings()
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("with nothing loaded yet, a missing file must still fail loudly")
