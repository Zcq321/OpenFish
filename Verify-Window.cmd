@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 2
set "fish_mode="
if /i "%~1"=="--fill" set "fish_mode=--fill"
"runtime\python.exe" -I -B -X utf8 windows\desktop_check.py --window %fish_mode%
set "fish_rc=%ERRORLEVEL%"
popd
pause
exit /b %fish_rc%
