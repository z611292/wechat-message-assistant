@echo off
setlocal
cd /d "%~dp0"
if not exist "requirements.txt" goto :extract_first
if not exist "app.py" goto :extract_first
if not exist "logic.py" goto :extract_first
if not exist "wechat_driver.py" goto :extract_first
if not exist "clipboard_win.py" goto :extract_first
if not exist "batch.py" goto :extract_first
set "PYTHON_CMD="
where py >nul 2>nul
if not errorlevel 1 (
  for %%V in (3.12 3.11 3.10) do (
    if not defined PYTHON_CMD (
      py -%%V -c "import sys; import tkinter" >nul 2>nul
      if not errorlevel 1 set "PYTHON_CMD=py -%%V"
    )
  )
)
if not defined PYTHON_CMD (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys, tkinter; assert (3,10) <= sys.version_info[:2] <= (3,12)" >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
  )
)
if not defined PYTHON_CMD (
  echo Python 3.10-3.12 is required. Install 64-bit Python with Tcl/Tk and try again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creating local environment...
  %PYTHON_CMD% -m venv .venv
  if errorlevel 1 goto :failed
)
if not exist ".venv\.deps-ready" (
  echo Installing dependencies from PyPI. Internet access is required.
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto :failed
  echo ready>".venv\.deps-ready"
)
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto :failed
exit /b 0
:extract_first
echo ERROR: Project files are missing.
echo Right-click the ZIP file, choose Extract All, and run Start.cmd
echo from the extracted wechat-assistant folder.
pause
exit /b 1
:failed
echo Startup failed. Check the error above.
pause
exit /b 1
