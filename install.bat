@echo off
REM PerfForge - one-time setup on Windows. Double-click this file.
setlocal
cd /d "%~dp0"
title PerfForge setup
echo.
echo  ============================================
echo    PerfForge - setting up (one time, ~3 min)
echo  ============================================
echo.

REM 1. Python 3.10+ (installs Python 3.12 with winget if missing)
set "PY="
where py >nul 2>nul && (py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul && set "PY=py -3")
if not defined PY (
  where python >nul 2>nul && (python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul && set "PY=python")
)
if not defined PY (
  echo  Python 3.10 or newer not found - installing Python 3.12 ...
  where winget >nul 2>nul || (
    echo  winget is not available. Install Python 3.12 from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^),
    echo  then run install.bat again.
    pause & exit /b 1
  )
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  if not exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    echo  Python was installed but this window cannot see it yet. Close it and double-click install.bat again.
    pause & exit /b 1
  )
)
echo  Using: %PY%

REM 2. Private environment so nothing else on the PC is touched
if not exist ".venv\Scripts\python.exe" (
  echo  Creating a private Python environment in .venv ...
  %PY% -m venv .venv || (echo  Could not create .venv & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check -q

REM 3. Packages (app + recorders + Locust). Behind a company proxy set HTTPS_PROXY first.
echo  Installing packages ...
".venv\Scripts\python.exe" -m pip install -r requirements-local.txt --disable-pip-version-check -q || (
  echo  Package install failed. If you are behind a proxy: set HTTPS_PROXY=http://proxy:port and run again.
  pause & exit /b 1
)

REM 4. Browser for the web recorder (optional - skip quietly if blocked)
".venv\Scripts\python.exe" -m playwright install chromium >nul 2>nul && echo  Web recorder browser ready. || echo  (Web recorder browser skipped - HAR upload still works.)

REM 5. Optional tools to run the scripts: k6 (winget) - JMeter you install yourself
where k6 >nul 2>nul || (where winget >nul 2>nul && winget install -e --id GrafanaLabs.k6 --accept-package-agreements --accept-source-agreements >nul 2>nul && echo  k6 installed.)

echo.
echo  Done. Start PerfForge any time with run.bat
echo.
pause
