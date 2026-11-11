@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Equity Trading Skill - One-Click Paper Launcher
color 0B

echo ================================================================
echo   EQUITY TRADING SKILL - SWING + POSITIONAL + INTRADAY
echo   WINDOWS ONE-CLICK LAUNCHER  ^|  PAPER TRADING ONLY
echo ================================================================
echo.

rem Locate an existing checkout beside this BAT, or download the private repo.
set "ROOT=%~dp0"
if exist "%ROOT%india_trader\__main__.py" goto :repo_ready
if exist "%ROOT%Equity-trading-skill-\india_trader\__main__.py" (
    set "ROOT=%ROOT%Equity-trading-skill-\"
    goto :repo_ready
)

echo No project checkout found next to this batch file.
echo Cloning the private repository on its development branch...
where git >nul 2>&1
if errorlevel 1 (
    echo ERROR: Git is not available. Install Git or put this BAT in the repository folder.
    goto :failed
)
git clone --branch development/source-reuse-integration --single-branch "https://github.com/Navee569/Equity-trading-skill-.git" "%ROOT%Equity-trading-skill-"
if errorlevel 1 (
    echo ERROR: Git clone failed. Sign in to GitHub with access to the private repo.
    goto :failed
)
set "ROOT=%ROOT%Equity-trading-skill-\"

:repo_ready
cd /d "%ROOT%"
if errorlevel 1 goto :failed
if not exist "india_trader\__main__.py" (
    echo ERROR: This is not a valid Equity Trading Skill project folder.
    goto :failed
)
if not exist ".equity_launcher" mkdir ".equity_launcher"
set "PY=%ROOT%.venv\Scripts\python.exe"

rem Prevent a second dashboard/worker stack from being started by another click.
powershell -NoProfile -Command "try { $c = New-Object System.Net.Sockets.TcpClient('127.0.0.1',8765); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    echo Port 8765 is already in use. Checking for missing paper workers...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%RESUME_MISSING_EQUITY_WORKERS_WINDOWS.ps1"
    if errorlevel 1 (
        echo WARNING: Worker recovery needs attention. Review the message above.
        goto :failed
    )
    echo Opening a fresh dashboard page...
    start "" "http://127.0.0.1:8765/?v=%RANDOM%"
    goto :done
)

rem Detect a surviving worker even when the dashboard has crashed.
rem Port 8765 alone cannot prevent duplicate scanners/sockets after a UI outage.
powershell -NoProfile -Command "$workers = @(Get-Process -Name cmd -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -like 'Equity - *' }); if ($workers.Count -gt 0) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    echo Equity worker windows are already running, but the dashboard port is free.
    echo Not starting duplicate workers or another Upstox data socket.
    echo Close the old Equity worker windows before relaunching the complete stack.
    goto :failed
)

rem A new commit changes the setup key so dependencies/build are refreshed.
set "REV=unknown"
for /f "delims=" %%H in ('git rev-parse HEAD 2^>nul') do set "REV=%%H"
set "READY_REV="
if exist ".equity_launcher\setup_revision.txt" set /p READY_REV=<".equity_launcher\setup_revision.txt"

if not exist "%PY%" (
    echo [1/5] Creating a private Python virtual environment...
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -c "import sys;sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
        if not errorlevel 1 py -3 -m venv ".venv"
    )
    if not exist "%PY%" (
        where python >nul 2>&1
        if errorlevel 1 (
            echo ERROR: Python 3.11 or newer is required.
            goto :failed
        )
        python -c "import sys;sys.exit(0 if sys.version_info >= (3,11) else 1)"
        if errorlevel 1 (
            echo ERROR: Python must be version 3.11 or newer.
            goto :failed
        )
        python -m venv ".venv"
    )
    if not exist "%PY%" (
        echo ERROR: Could not create .venv.
        goto :failed
    )
)

if not "%READY_REV%"=="%REV%" goto :first_setup
if not exist "frontend\dist\index.html" goto :first_setup
if not exist ".equity_launcher\setup_revision.txt" goto :first_setup
echo [1/5] Existing dependencies and frontend build found.
goto :setup_done

:first_setup
echo [1/5] Installing required Python packages (first run or new commit)...
"%PY%" -m pip install --disable-pip-version-check -r requirements-web.txt -r requirements-swing.txt -r requirements-positional.txt PyYAML
if errorlevel 1 (
    echo ERROR: Required Python dependency installation failed.
    goto :failed
)
rem The SDKs are optional for a browser-only setup; fallback data use is restricted.
"%PY%" -m pip install --disable-pip-version-check -r requirements-market-data.txt
if errorlevel 1 echo WARNING: Optional broker market-data SDKs could not be installed.

echo [2/5] Checking frontend build...
where npm.cmd >nul 2>&1
if errorlevel 1 (
    if not exist "frontend\dist\index.html" (
        echo ERROR: Node.js/npm is needed to build the frontend once.
        echo Install Node.js 24, or use an existing build under frontend\dist.
        goto :failed
    )
    echo WARNING: npm unavailable; using existing frontend build.
) else (
    pushd frontend
    call npm ci
    if errorlevel 1 (
        popd
        echo ERROR: npm ci failed.
        goto :failed
    )
    call npm run build
    if errorlevel 1 (
        popd
        echo ERROR: Frontend build failed.
        goto :failed
    )
    popd
)
if not exist "frontend\dist\index.html" (
    echo ERROR: Dashboard build output is missing.
    goto :failed
)
> ".equity_launcher\setup_revision.txt" echo %REV%

:setup_done
echo [3/5] Checking local paper state and database...
"%PY%" -m india_trader step11-preflight --root .
if errorlevel 1 (
    echo ERROR: Local paper state needs attention. Workers will NOT be started.
    echo Review the preflight output above. Never automatically reset a ledger.
    goto :failed
)
"%PY%" -m india_trader deploy database --once
if errorlevel 1 (
    echo ERROR: Operations database check failed. Workers will NOT be started.
    goto :failed
)

echo [4/5] Starting paper-only services in minimized windows...
rem Independent session status is required before paper fills. All five
rem missing services must start even while the NSE exchange is closed.
echo  - NSE live-session watcher
start "Equity - NSE Session" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader session-runtime run --interval 15"
echo  - Verified official NIFTY 500 constituent refresh
start "Equity - NIFTY 500" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader.nifty500_universe run --interval 3600"
echo  - Upstox NIFTY 500 single-page Full-mode feed
start "Equity - Full Rotation" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader.full_rotation_bridge run --dwell 30"
echo  - Database heartbeat
start "Equity - DB" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy database"
echo  - Durable job orchestrator
start "Equity - Orchestrator" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy orchestrator"
echo  - Market scanner
start "Equity - Scanner" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy worker scanner --event-driven"
echo  - AI committee (uses configured settings / budget)
start "Equity - AI Committee" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy worker committee --event-driven"
echo  - Intraday paper trading monitor
start "Equity - Intraday Paper" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy worker paper --event-driven"
echo  - Independent Swing market-hours paper protection
start "Equity - Swing Protection" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader swing-protection run --interval 15"
echo  - Independent Positional market-hours paper protection
start "Equity - Positional Protection" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader positional-protection run --interval 15"
echo  - Swing and positional overnight paper trading
start "Equity - Overnight" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy worker overnight --event-driven"
echo  - Midnight NIFTY 500 overnight research
start "Equity - Universe" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader overnight-universe run"
echo  - Optional paper alerts
start "Equity - Notifications" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader deploy notifications --event-driven"
echo  - Dashboard backend
start "Equity - Dashboard" /MIN /D "%ROOT%" "%ComSpec%" /K ""%PY%" -m india_trader web serve"

echo [5/5] Checking local dashboard startup...
powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 40;$i++){try{$r=Invoke-WebRequest -Uri 'http://127.0.0.1:8765/' -UseBasicParsing -TimeoutSec 2; if($r.StatusCode -eq 200){$ok=$true;break}}catch{}; Start-Sleep -Milliseconds 500}; if($ok){exit 0}else{exit 1}" >nul 2>&1
if errorlevel 1 (
    echo WARNING: Dashboard did not respond yet. Check the minimized 'Equity - Dashboard' window for errors.
    echo Once working, open http://127.0.0.1:8765
    goto :failed
)
start "" "http://127.0.0.1:8765"
echo.
echo SUCCESS: Dashboard opened at http://127.0.0.1:8765
echo All paper services were launched; individual workers still need to be healthy.
echo Official NIFTY 500 membership refresh is independent of cash market hours.
echo Check minimized NIFTY 500, NSE Session, Full Rotation, Swing Protection,
echo and Positional Protection windows if their health remains unavailable.
echo Configure Swing / Positional accounts and EOD automation in Settings.
echo Local access key location: trader\state\ui-access-token.txt
echo Keep the minimized service windows running to continue background work.
echo No real broker orders are sent by this application.
goto :done

:failed
echo.
echo Setup/startup did not fully succeed. See the message above.
echo You can rerun this launcher after fixing the issue.
echo Press any key to close this launcher window.
pause >nul
exit /b 1

:done
echo.
echo This launcher can now be closed; service windows stay open.
echo Press any key to close this launcher window.
pause >nul
exit /b 0
