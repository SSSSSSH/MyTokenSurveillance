@echo off
setlocal enabledelayedexpansion
rem start.bat - Windows cmd.exe start script for MyTokenSurveillance.
rem - Creates a virtualenv in .venv on first run (if missing).
rem - Installs/updates dependencies from requirements.txt.
rem - Starts the FastAPI app with uvicorn.
rem
rem Usage:
rem     start.bat            start on 127.0.0.1:8000 (or HOST/PORT from .env)
rem     start.bat --reload   start with auto-reload for development

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    python -m venv .venv 2>nul
)

if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else (
    rem "python -m venv" is unavailable (e.g. a Windows embeddable Python
    rem distribution with no venv module). Fall back to the system
    rem interpreter directly rather than failing the whole script.
    echo Could not create/find a .venv virtual environment -- falling back to the system python on PATH.
    set "PYTHON_EXE=python"
)

echo Installing dependencies ...
"%PYTHON_EXE%" -m pip install --upgrade pip --quiet
"%PYTHON_EXE%" -m pip install -r requirements.txt --quiet

if not exist ".env" (
    echo No .env found -- copying .env.example. Fill in real credentials before relying on real collectors.
    copy /y ".env.example" ".env" >nul
)

rem Load simple KEY=VALUE lines from .env into the process environment so
rem HOST/PORT below and every collector's credentials are available.
for /f "usebackq tokens=1,* delims==" %%A in (`findstr /v "^#" ".env"`) do (
    if not "%%A"=="" set "%%A=%%B"
)

if "%HOST%"=="" set "HOST=127.0.0.1"
if "%PORT%"=="" set "PORT=8000"

echo Starting MyTokenSurveillance on http://%HOST%:%PORT% ...
"%PYTHON_EXE%" -m uvicorn backend.main:app --host %HOST% --port %PORT% %*
