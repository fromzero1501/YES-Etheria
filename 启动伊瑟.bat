@echo off
setlocal
cd /d "%~dp0"
set "PY=D:\SoftWare\basicSoftWare\yes-bd2\data\apps\yes-bd2\python\python.exe"
if exist "%PY%" goto run
echo Python interpreter not found:
echo   %PY%
echo Install yes-bd2 again, or edit PY in this file.
pause
exit /b 1
:run
start "" "%PY%" main.py
exit /b 0
