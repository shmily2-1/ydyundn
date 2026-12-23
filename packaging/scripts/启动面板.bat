@echo off
setlocal
cd /d "%~dp0"
title 移动云电脑保活面板 - 启动

if exist "data\panel.pid" (
    for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json).pid"`) do set OLDPID=%%P
)
if defined OLDPID (
    tasklist /FI "PID eq %OLDPID%" 2>nul | findstr /i "EcloudPanel.exe" >nul
    if not errorlevel 1 (
        echo [提示] 面板已在运行（PID %OLDPID%）。如需重启请运行 重启面板.bat
        call "%~dp0打开面板.bat"
        exit /b 0
    )
)

echo [启动] 正在后台启动面板（无窗口模式）...
wscript.exe //nologo "%~dp0启动面板-无窗口.vbs"

rem 等待就绪（最多 40 秒）
set /a N=0
:wait
set /a N+=1
if %N% GTR 40 goto fail
ping -n 2 127.0.0.1 >nul
if not exist "data\panel.pid" goto wait
powershell -NoProfile -Command "$p=(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json); try { (Invoke-WebRequest -UseBasicParsing -Uri ('http://127.0.0.1:'+$p.panel_port+'/api/panel/me') -TimeoutSec 2).StatusCode | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 goto wait

for /f "usebackq delims=" %%U in (`powershell -NoProfile -Command "$p=(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json); 'http://127.0.0.1:'+$p.panel_port"`) do set URL=%%U
echo [OK] 面板已启动: %URL%
if exist "data\首次运行密码.txt" (
    echo [提示] 管理密码见 data\首次运行密码.txt
)
start "" "%URL%"
exit /b 0

:fail
echo [错误] 启动超时。请查看 data\public_backend.log 或直接双击 EcloudPanel.exe 看报错。
pause
exit /b 1
