"""Windows notifications raised by the app itself, so they show with the dashboard closed.

A notification stays on screen until it is dismissed (scenario "reminder") and is kept in the notification centre;
clicking it, or its Open button, opens a dashboard page in the browser. It never does anything else: no notification
approves or places a bet.

Shown through Windows PowerShell (powershell.exe, part of Windows), which can reach the Windows notification API without
another package. The text is handed over in an environment variable, never as part of the command."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from xml.sax.saxutils import escape, quoteattr

from backend.core.settings import cfg

APP_ID = "SportsAnalyzer.App"  # under this name Windows lists it in Settings > System > Notifications
# Registers the name Windows shows on top of the notification, then shows it. Prints Windows' own answer: Enabled, or
# why it stays silent (DisabledForApplication, DisabledForUser, ...).
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$key = "HKCU:\Software\Classes\AppUserModelId\$env:SA_TOAST_APP"
if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
Set-ItemProperty -Path $key -Name DisplayName -Value 'SportsAnalyzer'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:SA_TOAST_XML)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:SA_TOAST_APP)
$notifier.Show((New-Object Windows.UI.Notifications.ToastNotification $xml))
Write-Output "setting=$($notifier.Setting)"
"""


def switched_off() -> bool:
    """The owner's main notifications switch in Windows (Settings > System > Notifications) is off: nothing shows,
    whichever app sends it. Only read, never changed."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\PushNotifications") as key:
            return winreg.QueryValueEx(key, "ToastEnabled")[0] == 0
    except OSError:  # never touched: on
        return False


def page_link(path: str) -> str:
    return f"http://localhost:{os.environ.get('SA_DASHBOARD_PORT') or cfg('startup.dashboard_port')}{path}"


def toast_xml(title: str, lines: list[str], link: str) -> str:
    text = "".join(f"<text>{escape(t)}</text>" for t in [title, *lines[:2]])  # Windows shows a title and two lines
    return (f'<toast scenario="reminder" activationType="protocol" launch={quoteattr(link)}>'
            f'<visual><binding template="ToastGeneric">{text}</binding></visual>'
            f'<actions><action content="Open" activationType="protocol" arguments={quoteattr(link)}/>'
            f'<action content="Dismiss" activationType="system" arguments="dismiss"/></actions></toast>')


def _show(xml: str) -> tuple[bool, str | None]:
    try:
        done = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
                              env={**os.environ, "SA_TOAST_XML": xml, "SA_TOAST_APP": APP_ID}, capture_output=True,
                              text=True, errors="replace", timeout=cfg("approvals.notify_timeout_seconds"),
                              creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Windows PowerShell did not answer ({type(exc).__name__})"
    if done.returncode != 0 or "setting=" not in done.stdout:
        return False, (done.stderr.strip().splitlines() or ["Windows gave no reason"])[0][:300]
    setting = done.stdout.split("setting=")[-1].strip()
    if setting.startswith("Disabled"):
        return False, ("notifications are switched off in Windows (Settings > System > Notifications; "
                       f"Windows says {setting})")
    return True, None


async def show(title: str, lines: list[str], path: str) -> tuple[bool, str | None]:
    """Show one notification that opens dashboard page `path`. Returns (shown, why not)."""
    if sys.platform != "win32":
        return False, "notifications need Windows"
    return await asyncio.to_thread(_show, toast_xml(title, lines, page_link(path)))
