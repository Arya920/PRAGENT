@echo off
rem Starts PRAgent with Docker Desktop and opens it in your browser. Stop it with stop.bat.
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title PRAgent

where docker >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Docker is not installed on this computer.
  echo  Install Docker Desktop from https://www.docker.com/products/docker-desktop/ and run start.bat again,
  echo  or use the portable Windows version of PRAgent, which needs nothing else. See INSTALL.md.
  echo.
  pause
  exit /b 1
)
docker compose version >nul 2>nul
if errorlevel 1 (
  echo.
  echo  This Docker installation has no "docker compose". Update Docker Desktop and run start.bat again.
  echo.
  pause
  exit /b 1
)
docker info >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Docker Desktop is installed but not running.
  echo  Start Docker Desktop, wait until it shows "Engine running", then run start.bat again.
  echo.
  pause
  exit /b 1
)

set "PRAGENT_PORT=5000"
if exist "config.env" (
  for /f "usebackq eol=# tokens=1,2 delims==	 " %%A in ("config.env") do (
    if /i "%%A"=="PRAGENT_PORT" set "PRAGENT_PORT=%%~B"
  )
)
set "URL=http://localhost:%PRAGENT_PORT%/"

set "RUNNING="
for /f %%I in ('docker compose ps --status running -q pragent 2^>nul') do set "RUNNING=%%I"
if not defined RUNNING (
  netstat -ano -p tcp | findstr /r /c:":%PRAGENT_PORT% .*LISTENING" >nul
  if not errorlevel 1 (
    echo.
    echo  Port %PRAGENT_PORT% is already used by another program.
    echo  Copy config.example.env to config.env, set PRAGENT_PORT to a free port ^(for example 5050^),
    echo  and run start.bat again.
    echo.
    pause
    exit /b 1
  )
)

echo Starting PRAgent (the first start builds the image and can take a few minutes)...
docker compose up -d --build
if errorlevel 1 (
  echo.
  echo  PRAgent could not start. Details: docker compose logs pragent
  echo.
  pause
  exit /b 1
)

echo Waiting for PRAgent to answer on %URL% ...
for /l %%N in (1,1,60) do (
  curl -fs -o nul "%URL%api/v1/health" >nul 2>nul && goto ready
  ping -n 3 127.0.0.1 >nul
)
echo.
echo  PRAgent started but is not answering yet. Check: docker compose logs pragent
echo.
pause
exit /b 1

:ready
echo.
echo  PRAgent is running at %URL%
echo  It keeps running in the background, also after a restart of Docker Desktop. Stop it with stop.bat.
echo.
start "" "%URL%"
exit /b 0
