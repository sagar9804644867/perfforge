@echo off
REM PerfForge - start the app on this computer (data never leaves it). Close this window to stop.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo  First run install.bat
  pause & exit /b 1
)
set PERFFORGE_LOCAL=1
set STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
echo  PerfForge is starting at http://localhost:8501 ...
".venv\Scripts\python.exe" -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
pause
