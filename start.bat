@echo off
:: SMAX Platform - Start all services
:: Double-click this file or run: start.bat

set ROOT=%~dp0
set BACKEND=%ROOT%backend
set FRONTEND=%ROOT%frontend

echo ============================================
echo   SMAX Platform - Starting all services
echo ============================================
echo.

:: Check if Redis is running
redis-cli ping >nul 2>&1
if errorlevel 1 (
    echo WARNING: Redis may not be running.
    echo Run: docker run -d -p 6379:6379 redis:7-alpine
    echo.
)

echo [1] Starting API Server on http://localhost:8000 ...
start "SMAX API Server" cmd /k "cd /d "%BACKEND%" && uvicorn api.main:app --port 8000 --reload"
timeout /t 2 /nobreak >nul

echo [2] Starting Bot Server on http://localhost:8001 ...
start "SMAX Bot Server" cmd /k "cd /d "%BACKEND%" && uvicorn bot.main:app --port 8001 --reload"
timeout /t 2 /nobreak >nul

echo [3] Starting Celery Worker ...
start "SMAX Celery Worker" cmd /k "cd /d "%BACKEND%" && celery -A api.celery_app worker --loglevel=info --concurrency=2 -P solo"
timeout /t 2 /nobreak >nul

echo [4] Starting Frontend on http://localhost:3000 ...
start "SMAX Frontend" cmd /k "cd /d "%FRONTEND%" && npm run dev"
timeout /t 3 /nobreak >nul

echo.
echo ============================================
echo   All services starting up!
echo.
echo   Frontend:   http://localhost:3000
echo   API:        http://localhost:8000
echo   Bot Server: http://localhost:8001
echo   API Docs:   http://localhost:8000/docs
echo ============================================
echo.
echo Opening browser...
start http://localhost:3000

pause
