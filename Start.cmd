@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" if defined VIRTUAL_ENV set "PY=%VIRTUAL_ENV%\Scripts\python.exe"
if not exist "%PY%" (
  echo Python environment not found. Follow the setup steps in README.md.
  goto failed
)
"%PY%" -B -X utf8 -c "import sys; assert sys.version_info[:2]==(3,14) and sys.maxsize>2**32, 'Python 3.14 x64 required'; sys.path.insert(0,'app'); import overlay, launch, backend, disk_actions, pythoncom" || goto failed
if /i "%~1"=="--check" (
  echo Codex Token Panel - environment OK
  exit /b 0
)
"%PY%" -B -X utf8 app\launch.py || goto failed
exit /b 0
:failed
echo Could not start Codex Token Panel. See README.md for troubleshooting.
if /i not "%~1"=="--check" pause
exit /b 1
