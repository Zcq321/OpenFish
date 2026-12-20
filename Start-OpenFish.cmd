@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto :badfolder
if not exist "runtime\python.exe" goto :missing
"runtime\python.exe" -I -B -X utf8 -m openfish.windows %*
set "fish_rc=%ERRORLEVEL%"
popd
if not "%fish_rc%"=="0" pause
exit /b %fish_rc%
:missing
echo Missing bundled runtime. Extract the entire OpenFish ZIP before starting.
popd
pause
exit /b 2
:badfolder
echo Cannot open the OpenFish directory. Extract it to a writable local folder.
pause
exit /b 2
