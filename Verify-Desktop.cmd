@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 2
"runtime\python.exe" -I -B -X utf8 windows\desktop_check.py
set "fish_rc=%ERRORLEVEL%"
popd
pause
exit /b %fish_rc%
