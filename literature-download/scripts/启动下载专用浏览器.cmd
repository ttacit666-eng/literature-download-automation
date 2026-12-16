@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
if not defined LOCALAPPDATA (
    echo 未找到用户应用数据目录，已取消启动。
    pause
    exit /b 1
)
set "APP="
for %%D in ("%ProgramFiles(x86)%" "%ProgramFiles%" "%LOCALAPPDATA%") do (
    if not defined APP if exist "%%~D\Microsoft\Edge\Application\msedge.exe" set "APP=%%~D\Microsoft\Edge\Application\msedge.exe"
)
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if not defined APP if exist "%%~D\Google\Chrome\Application\chrome.exe" set "APP=%%~D\Google\Chrome\Application\chrome.exe"
)
if not defined APP (
    echo 未找到 Edge 或 Chrome，请检查安装位置。
    pause
    exit /b 1
)
echo 仅用于下载文献。请在专用窗口中登录，完成后关闭整个专用窗口。
start "" "%APP%" --user-data-dir="%LOCALAPPDATA%\LiteratureDownload\browser_profile" --remote-debugging-port=9333 --remote-debugging-address=127.0.0.1 --no-first-run --new-window "https://www.cnki.net/" "https://spis.hnlat.com/" "https://www.sciencedirect.com/"
if errorlevel 1 (
    echo 浏览器未能启动。
    pause
    exit /b 1
)
endlocal
