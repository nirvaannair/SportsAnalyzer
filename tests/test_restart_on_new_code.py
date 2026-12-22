"""The API loads new code by itself (2026-12-22): after a git pull it used to keep running the old code until someone
restarted it, so merged fixes were not live (seen 2026-12-19)."""

from backend import automation
from backend.automation import code_version, packages_changed, restart_reason

OLD, NEW = "a" * 40, "b" * 40


def test_new_code_restarts_when_it_is_safe() -> None:
    assert restart_reason(OLD, NEW, packages=False, active_runs=[]).startswith("new code bbbbbbb")


def test_no_restart_without_new_code_or_while_it_is_unsafe(settings_override) -> None:
    assert restart_reason(OLD, OLD, False, []) is None
    assert restart_reason(None, NEW, False, []) is None  # no git: never
    assert restart_reason(OLD, NEW, packages=True, active_runs=[]) is None  # start.ps1 must install them
    assert restart_reason(OLD, NEW, False, ["training run #21"]) is None  # waits for the run
    settings_override({"automation": {"restart_on_new_code": False}})
    assert restart_reason(OLD, NEW, False, []) is None


def test_git_answers_for_this_checkout() -> None:
    head = code_version()
    assert head is not None and len(head) == 40
    assert not packages_changed(head, head)
    assert packages_changed(head, "0" * 40)  # an unknown commit counts as changed: be careful


async def test_the_check_exits_only_for_a_safe_restart(monkeypatch) -> None:
    exits: list[int] = []
    monkeypatch.setattr(automation, "code_version", lambda: NEW)
    monkeypatch.setattr(automation, "packages_changed", lambda old, new: False)
    monkeypatch.setattr("os._exit", exits.append)
    monkeypatch.setattr("logging.shutdown", lambda: None)

    async def runs() -> list[str]:
        return ["pattern run #4"]

    monkeypatch.setattr(automation, "active_runs", runs)
    warned: set[str] = set()
    await automation.restart_if_new_code(OLD, warned)
    assert exits == [] and len(warned) == 1

    async def none() -> list[str]:
        return []

    monkeypatch.setattr(automation, "active_runs", none)
    await automation.restart_if_new_code(OLD, warned)
    assert exits == [automation.cfg("automation.restart_exit_code")]
    await automation.restart_if_new_code(NEW, warned)  # already on the new code
    assert len(exits) == 1
