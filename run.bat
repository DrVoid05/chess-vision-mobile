@echo off
chcp 65001 >nul
cd /d "%~dp0"
python chess_bot.py
if errorlevel 1 pause
