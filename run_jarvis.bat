@echo off
title JARVIS Launcher
cd /d "%~dp0"
call .venv\Scripts\activate.bat
start "" .venv\Scripts\pythonw.exe main.py
exit
