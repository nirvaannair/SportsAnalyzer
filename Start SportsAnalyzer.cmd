@echo off
rem Double-click (or the desktop shortcut "SportsAnalyzer") to start everything and open the dashboard.
rem Clicked again while it runs: open the dashboard, restart with the newest version, or stop.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
