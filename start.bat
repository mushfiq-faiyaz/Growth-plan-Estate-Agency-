@echo off
cd /d "%~dp0"
title Maple Key Estates - Server

echo Starting Maple Key Estates server on http://127.0.0.1:8000 ...
echo Chat page: http://127.0.0.1:8000/
echo Dashboard: http://127.0.0.1:8000/dashboard
echo.

start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i = 0; $i -lt 60; $i++) { Start-Sleep -Seconds 1; try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { Start-Process 'http://127.0.0.1:8000/'; Start-Process 'http://127.0.0.1:8000/dashboard'; break } } catch {} }"

python -m uvicorn api:app --host 127.0.0.1 --port 8000 --reload
pause
