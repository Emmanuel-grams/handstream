@echo off
rem Rebuilds the private Python environment. Every file must match a SHA-256 in requirements.lock,
rem nothing runs code while installing, and nothing is installed outside this folder.
cd /d "%~dp0"
py -3.12 -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install --no-deps --only-binary :all: --require-hashes -r requirements.lock || goto failed
".venv\Scripts\python.exe" -m handstream.shortcuts || goto failed
echo.
echo Done. Start the app with the Handstream shortcut in this folder.
pause
exit /b 0
:failed
echo.
echo Setup did not finish. It needs Python 3.12 from python.org and an internet connection.
pause
exit /b 1
