@echo off
cd /d "%~dp0"
schtasks /Delete /TN "EcloudPanelKeepalive" /F >nul 2>&1
if errorlevel 1 (
    echo [提示] 未找到自启任务（可能本就未设置）。
) else (
    echo [OK] 已取消开机自启。
)
ping -n 3 127.0.0.1 >nul
exit /b 0
