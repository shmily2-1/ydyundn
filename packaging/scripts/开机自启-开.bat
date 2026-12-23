@echo off
setlocal
cd /d "%~dp0"
title 移动云电脑保活面板 - 开机自启
set VBS=%~dp0启动面板-无窗口.vbs
schtasks /Create /TN "EcloudPanelKeepalive" /TR "wscript.exe //nologo \"%VBS%\"" /SC ONLOGON /RL LIMITED /F >nul
if errorlevel 1 (
    echo [错误] 创建计划任务失败，请右键“以管理员身份运行”本脚本。
    pause
    exit /b 1
)
echo [OK] 已设置登录 Windows 后自动后台启动面板（任务名 EcloudPanelKeepalive）。
echo      取消请运行 开机自启-关.bat
ping -n 4 127.0.0.1 >nul
exit /b 0
