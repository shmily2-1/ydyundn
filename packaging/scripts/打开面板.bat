@echo off
setlocal
cd /d "%~dp0"
set URL=http://127.0.0.1:8088
if exist "data\panel.pid" (
    for /f "usebackq delims=" %%U in (`powershell -NoProfile -Command "$p=(Get-Content 'data\panel.pid' -Raw | ConvertFrom-Json); 'http://127.0.0.1:'+$p.panel_port"`) do set URL=%%U
)
start "" "%URL%"
exit /b 0
