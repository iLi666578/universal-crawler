@echo off
setlocal
cd /d "%~dp0"
title crawl

echo ============================================
echo   crawl - web scraping console
echo ============================================
echo.

rem ---- 1. locate python -------------------------------------------------
set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  echo [!] Python not found.
  echo     Install Python 3.10+ from https://www.python.org/downloads/
  echo     During setup, tick "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

rem ---- 2. version check ------------------------------------------------
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo [!] Python 3.10 or newer is required. Current:
  %PY% -c "import sys; print('    ' + sys.version.split()[0])"
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PY% -c "import sys;print(sys.version.split()[0])"') do set "PYVER=%%v"
echo [1/3] Python %PYVER%  ok

rem ---- 3. virtual env --------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo [2/3] First run: creating .venv and installing dependencies...
  echo       This takes a few minutes. Do not close this window.
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [!] Failed to create virtual environment.
    pause
    exit /b 1
  )
) else (
  echo [2/3] .venv  ok
)

".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
  echo.
  echo [!] Dependency install failed. Try a mirror:
  echo     .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
  echo.
  pause
  exit /b 1
)

rem ---- 4. run ----------------------------------------------------------
echo [3/3] Starting  http://127.0.0.1:8000
echo       Close this window to stop the service.
echo.
start "" http://127.0.0.1:8000
".venv\Scripts\python.exe" api.py

echo.
echo Service stopped.
pause
