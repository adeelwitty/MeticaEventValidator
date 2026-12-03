@echo off
rem Double-click to start the Metica Event Validator GUI (Windows).
rem The first run sets up a private Python environment in .venv (needs internet once).
rem Keep this window open while you use the GUI; close it to quit.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\mev.exe" goto run

echo First run: setting up the validator (about a minute)...
if exist ".venv" rmdir /s /q ".venv"

where uv >nul 2>nul
if not errorlevel 1 (
  uv venv -q .venv && uv pip install -q -e . --python .venv\Scripts\python.exe
  if errorlevel 1 goto fail
  goto run
)

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul
if errorlevel 1 goto nopython
%PY% -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -q -e .
if errorlevel 1 goto fail

:run
".venv\Scripts\mev.exe" gui
goto :eof

:nopython
echo Needs Python 3.11 or newer. Install it from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH"), or install uv: winget install astral-sh.uv
:fail
echo Setup failed.
pause
exit /b 1
