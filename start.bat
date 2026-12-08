@echo off
rem Launch yesEtheria from source with the project virtualenv.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run
rem Players unzip GitHub's "Source code" and run this (Bilibili, 2026-10-09);
rem without .venv the window closed with no hint.  chcp runs before the
rem Chinese lines are read, so they show right on any Windows.
chcp 65001 >nul
echo.
echo   这是 yesEtheria 的源码，不是给玩家用的安装包。
echo   玩家请到下面的网址下载安装包，安装后打开 yesEtheria：
echo   https://github.com/fromzero1501/YES-Etheria/releases/latest
echo.
echo   开发者请先照 README「从源码运行」建立 .venv。
echo.
start "" "https://github.com/fromzero1501/YES-Etheria/releases/latest"
pause
exit /b 1

:run
".venv\Scripts\python.exe" main.py
