@echo off
REM Auction execution filter (short-line candidates, 4-tier verdict).
REM Scheduled task DSHQuant-Auction runs this every weekday at 09:36.
REM Why 09:36 and not 09:26: Sina 1-min bars start at 09:31 (auction volume included
REM in the first bar), so the 09:32-09:35 bars must be complete to compute "hold".
REM NOTE: keep this file ASCII-only. Chinese text in .cmd breaks cmd.exe parsing
REM under the GBK code page (REM lines get split and executed as commands).
cd /d "%~dp0.."
".venv\Scripts\python.exe" -X utf8 scripts\auction_filter.py >> logs\auction_filter.log 2>&1
