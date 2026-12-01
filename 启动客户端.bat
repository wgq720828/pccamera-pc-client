@echo off
rem PC摄像头客户端启动器（双击运行）
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app.pyw
) else (
    start "" python app.pyw
)
