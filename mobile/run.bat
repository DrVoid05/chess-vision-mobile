@echo off
chcp 65001 >nul
cd /d "%~dp0.."
title Chess Vision AI Mobile
python -m mobile
pause
