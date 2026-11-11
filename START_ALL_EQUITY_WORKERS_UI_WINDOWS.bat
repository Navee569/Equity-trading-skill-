@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Equity Trading Skill - Start All Workers and UI

rem Use the checkout containing this launcher (paper trading only).
set "PROJECT=%~dp0"
set "LAUNCHER=%PROJECT%START_EQUITY_TRADING_SKILL.bat"

echo ===============================================================
echo   EQUITY TRADING SKILL - ALL WORKERS + DASHBOARD
echo   PAPER TRADING ONLY - NO REAL BROKER ORDERS
echo ===============================================================
echo.

if not exist "%PROJECT%\india_trader\__main__.py" (
    echo ERROR: Cannot find the project at:
    echo   %PROJECT%
    echo.
    echo Edit PROJECT in this batch file if you move your checkout.
    pause
    endlocal & exit /b 1
)
if not exist "%LAUNCHER%" (
    echo ERROR: The project's original one-click launcher is missing:
    echo   %LAUNCHER%
    echo.
    echo The checkout may be incomplete or on the wrong Git branch.
    pause
    endlocal & exit /b 1
)

cd /d "%PROJECT%"
if errorlevel 1 (
    echo ERROR: Could not enter project folder.
    pause
    endlocal & exit /b 1
)

rem Reuse the repo's tested launcher to avoid conflicting worker startup.
rem It prepares dependencies and UI, runs paper-state preflight,
rem avoids starting duplicate services if the dashboard is running,
rem and launches database, orchestrator, scanner, AI committee worker,
rem intraday paper worker, overnight paper worker, full-universe
rem worker, notifications and dashboard in separate minimized windows.
rem The AI committee respects its disabled-by-default settings.
echo Starting from: %PROJECT%
echo Dashboard: http://127.0.0.1:8765
echo.
call "%LAUNCHER%"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo.
    echo Startup was not successful. Review errors above.
)
endlocal & exit /b %RESULT%
