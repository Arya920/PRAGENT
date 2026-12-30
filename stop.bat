@echo off
rem Stops PRAgent. Saved data and credentials are kept; start again with start.bat.
setlocal EnableExtensions
cd /d "%~dp0"
where docker >nul 2>nul
if errorlevel 1 (
  echo Docker is not installed, so PRAgent cannot be running in Docker.
  pause
  exit /b 1
)
docker compose stop
if errorlevel 1 (
  echo Could not stop PRAgent. Is Docker Desktop running?
  pause
  exit /b 1
)
echo PRAgent stopped. Your saved data is kept. Start it again with start.bat.
ping -n 4 127.0.0.1 >nul
exit /b 0
