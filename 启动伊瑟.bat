@echo off
setlocal
rem Launch the workspace copy as admin from this script, so a failed
rem elevation is visible (elevate.err) instead of a silent flash.
rem runtime\python.exe is a hard link to the installed interpreter with
rem Lib / DLLs / tcl / Scripts junctioned beside it: no PYTHONHOME needed.
cd /d "%~dp0"
set "PY=%~dp0runtime\python.exe"
if exist "%PY%" goto run
echo Runtime interpreter not found: %PY%
pause
exit /b 1
:run
set "OKETHERIA_PY=%PY%"
set "OKETHERIA_CWD=%~dp0"
del /q "%~dp0elevate.pid" 2>nul
del /q "%~dp0elevate.err" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; try { $p=Start-Process -FilePath $env:OKETHERIA_PY -ArgumentList 'main.py' -WorkingDirectory $env:OKETHERIA_CWD -Verb RunAs -PassThru; Set-Content -LiteralPath (Join-Path $env:OKETHERIA_CWD 'elevate.pid') -Value $p.Id -Encoding ascii } catch { Set-Content -LiteralPath (Join-Path $env:OKETHERIA_CWD 'elevate.err') -Value $_.Exception.ToString() -Encoding utf8; exit 1 }"
if errorlevel 1 (
  echo Elevation failed - see elevate.err next to this file.
  pause
)
exit /b 0