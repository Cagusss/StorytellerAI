@echo off
rem Optional: the app starts its own image maker when a picture is requested.
title StorytellerAI images
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Run start.bat once first.
    pause
    exit /b 1
)
.venv\Scripts\python.exe image_server.py %*
if errorlevel 1 pause
