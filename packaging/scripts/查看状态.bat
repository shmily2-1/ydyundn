@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title 移动云电脑保活面板 - 状态
echo ============================================
echo  移动云电脑保活面板 - 运行状态
echo ============================================
if not exist "data\panel.pid" (
    echo 状态: 未运行
    echo 启动请运行 启动面板.bat
    pause
    exit /b 0
)
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json).pid"`) do set PID=%%P
for /f "usebackq delims=" %%U in (`powershell -NoProfile -Command "$p=(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json); 'http://127.0.0.1:'+$p.panel_port"`) do set URL=%%U
for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json).started_at"`) do set ST=%%T
tasklist /FI "PID eq %PID%" 2>nul | findstr /i "EcloudPanel.exe" >nul
if errorlevel 1 (
    echo 状态: 已退出（残留 PID 记录，启动面板.bat 会自动重新拉起）
) else (
    echo 状态: 运行中  PID=%PID%
    echo 地址: %URL%
    echo 启动时间: %ST%
    powershell -NoProfile -Command "$p=(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json); try { $r=Invoke-WebRequest -UseBasicParsing -Uri ('http://127.0.0.1:'+$p.panel_port+'/api/panel/me') -TimeoutSec 3; Write-Host ('HTTP 检查: '+$r.StatusCode+' OK') } catch { Write-Host 'HTTP 检查: 无响应' }"
)
echo ============================================
pause
exit /b 0
