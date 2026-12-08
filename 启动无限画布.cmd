@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo SafeDesk Python environment is missing.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m apps.infinite_canvas_desktop
goto finish

:finish
if errorlevel 1 pause
