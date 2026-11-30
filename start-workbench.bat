@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"

set "WSL_DISTRO=Ubuntu-24.04"
set "MODE=%~1"
if "%MODE%"=="" set "MODE=start"

if /I "%MODE%"=="stop" goto :DO_STOP
if /I "%MODE%"=="--stop" goto :DO_STOP
if /I "%MODE%"=="status" goto :DO_STATUS
if /I "%MODE%"=="--status" goto :DO_STATUS
goto :DO_START

:DO_STOP
echo [WSL] Stopping Network Workbench...
wsl.exe -d %WSL_DISTRO% -u root -- bash -c "pkill -f wsl-keepalive-workbench 2>/dev/null || true; sed -i 's/\r$//' start-workbench.sh stop-workbench.sh && bash start-workbench.sh --stop"
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:DO_STATUS
wsl.exe -d %WSL_DISTRO% -u root -- bash -c "sed -i 's/\r$//' start-workbench.sh && bash start-workbench.sh --status"
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:DO_START
echo [1/3] Waking up WSL (%WSL_DISTRO%) and starting Network Workbench...
wsl.exe -d %WSL_DISTRO% -u root -- bash -c "sed -i 's/\r$//' start-workbench.sh stop-workbench.sh && bash start-workbench.sh --start"
if errorlevel 1 (
    echo [ERROR] Failed to start Network Workbench in WSL.
    popd
    if /I not "%MODE%"=="--no-browser" pause
    exit /b 1
)

echo [2/3] Ensuring WSL2 background keepalive is active (prevents idle auto-shutdown)...
powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process -Filter \"Name='wsl.exe'\" | Where-Object { $_.CommandLine -like '*wsl-keepalive-workbench*' }; if (-not $p) { Start-Process -FilePath 'wsl.exe' -ArgumentList '-d','%WSL_DISTRO%','-u','root','--','bash','-c','exec -a wsl-keepalive-workbench sleep infinity' -WindowStyle Hidden }"

if /I "%MODE%"=="--no-browser" goto :NO_OPEN
echo [3/3] Opening http://127.0.0.1:8765/ in browser...
start "" "http://127.0.0.1:8765/"
goto :DONE

:NO_OPEN
echo [3/3] Workbench ready at http://127.0.0.1:8765/

:DONE
popd
endlocal
