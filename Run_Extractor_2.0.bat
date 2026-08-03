@echo off
title Plus One Tally Extractor 2.0
cd /d "%~dp0"

echo Starting Plus One Tally Extractor 2.0...
python main.py

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo An error occurred while launching Extractor 2.0.
    pause
)
