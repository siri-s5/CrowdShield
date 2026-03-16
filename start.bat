@echo off
REM Stampede Detector - All-in-One Launcher

echo.
echo ====================================================================
echo   STAMPEDE DETECTOR - Starting System
echo ====================================================================
echo.

REM Check if Python is installed
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Please install Python 3.x
    pause
    exit /b 1
)

REM Start the Python backend
echo [INFO] Starting backend server...
start "Stampede Detector Backend" python stampede_detector.py

REM Wait longer for Flask to start
echo [INFO] Waiting 5 seconds for server to initialize...
timeout /t 5 /nobreak

REM Open dashboard - try multiple times
echo [INFO] Opening dashboard in browser...
start http://127.0.0.1:5000
timeout /t 1 /nobreak
start http://127.0.0.1:5000

echo.
echo ====================================================================
echo   Dashboard: http://127.0.0.1:5000
echo   Manually open if not appearing: http://127.0.0.1:5000
echo ====================================================================
echo.

pause
