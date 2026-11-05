@echo off
setlocal
cd /d "%~dp0"
title crawl

echo ============================================
echo   crawl - web scraping console
echo ============================================
echo.

rem ---- 1. locate python ------------------------------------------------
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

%PY% -c "import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)"
if errorlevel 1 (
  echo [!] Python 3.10 or newer is required. Current:
  %PY% -c "import sys;print('    '+sys.version.split()[0])"
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PY% -c "import sys;print(sys.version.split()[0])"') do set "PYVER=%%v"
echo [1/3] Python %PYVER%

rem ---- 2. virtual env + dependencies ------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo [2/3] First run: creating .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [!] Failed to create virtual environment.
    pause
    exit /b 1
  )
)

set "NEED_INSTALL=1"
".venv\Scripts\python.exe" -c "import fastapi,uvicorn,yaml,bs4,requests,lxml,websockets,webview" >nul 2>nul
if errorlevel 1 (
  rem something is missing, install below
) else (
  ".venv\Scripts\python.exe" -c "import hashlib,pathlib,sys;p=pathlib.Path('requirements.txt');s=pathlib.Path('.venv/.req-stamp');sys.exit(0 if s.exists() and s.read_text().strip()==hashlib.md5(p.read_bytes()).hexdigest() else 1)" >nul 2>nul
  if not errorlevel 1 set "NEED_INSTALL=0"
)

if "%NEED_INSTALL%"=="1" (
  echo [2/3] Installing dependencies ...
  echo       First time takes a few minutes.
  rem Try the official index first, but fail fast instead of hanging.
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --timeout 15 --retries 1 -r requirements.txt
  if errorlevel 1 (
    echo       Official index unreachable, switching to Tsinghua mirror ...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --timeout 30 -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
      echo.
      echo [!] Install failed. Run this by hand to see the real error:
      echo     .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
      echo.
      pause
      exit /b 1
    )
  )
  ".venv\Scripts\python.exe" -c "import hashlib,pathlib;pathlib.Path('.venv/.req-stamp').write_text(hashlib.md5(pathlib.Path('requirements.txt').read_bytes()).hexdigest())"
) else (
  echo [2/3] dependencies ready
)

rem ---- 3. run ----------------------------------------------------------
echo [3/3] Starting  http://127.0.0.1:8000
echo       Close this window to stop the service.
echo.
start "" http://127.0.0.1:8000
".venv\Scripts\python.exe" api.py

echo.
echo Service stopped.
pause
