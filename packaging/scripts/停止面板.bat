@echo off
setlocal
cd /d "%~dp0"
title 移动云电脑保活面板 - 停止

if not exist "data\panel.pid" (
    echo [提示] 未发现运行记录（data\panel.pid 不存在），面板可能未启动。
    rem 兜底：按映像名结束本目录的 EcloudPanel 进程
    powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='EcloudPanel.exe'\" | Where-Object { $_.ExecutablePath -like '%~dp0*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
    exit /b 0
)

for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json).pid"`) do set PID=%%P
echo [停止] 正在停止面板（PID %PID%）及其全部保活子进程...
taskkill /PID %PID% /T /F >nul 2>&1

rem 兜底清理同目录残留进程
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='EcloudPanel.exe'\" | Where-Object { $_.ExecutablePath -like '%~dp0*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

del /q "data\panel.pid" >nul 2>&1
echo [OK] 已停止。全部保活已终止。
ping -n 3 127.0.0.1 >nul
exit /b 0
