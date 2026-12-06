@echo off
setlocal
cd /d "%~dp0"

rem Python finden (py-Launcher bevorzugt)
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Python 3.10 oder neuer wird benoetigt: https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Richte die Anwendung beim ersten Start ein ...
    %PY% -m venv .venv || goto :error
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :error
)

".venv\Scripts\python.exe" -m berichtsheft %*
exit /b %errorlevel%

:error
echo Die Einrichtung ist fehlgeschlagen.
pause
exit /b 1
