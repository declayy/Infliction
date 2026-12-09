@echo off
title INFLICTION
cd /d "%~dp0"

echo.
echo   INFLICTION
echo   ==========
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo   [!] Python nicht gefunden. Bitte Python 3.10+ installieren.
  pause
  exit /b 1
)

if not exist "frontend\node_modules" (
  echo   [..] Installiere Abhaengigkeiten...
  pushd frontend
  call npm install --no-audit --no-fund
  popd
)

echo   [..] Starte Backend und Editor...
echo.
cd frontend
call npm start
