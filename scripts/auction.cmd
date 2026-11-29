@echo off
REM 竞价执行过滤（短线候选四档裁决）—— 计划任务 DSHQuant-Auction 每日 9:36 调用
REM 为什么不是 9:26：新浪 1 分钟线首根是 09:31（含集合竞价量），要等 09:35 那根收完
REM 才能算"承接"，所以定在 09:36（仍早于多数手动下单时点）。
cd /d "%~dp0.."
".venv\Scripts\python.exe" -X utf8 scripts\auction_filter.py >> logs\auction_filter.log 2>&1
