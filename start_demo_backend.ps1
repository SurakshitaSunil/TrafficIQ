# Starts the demo backend (FastAPI on port 8000) against data\trafficiq_demo.db, detached
# and hidden so it keeps running after this window closes. Logs: data\demo_backend.*.log
$root = $PSScriptRoot

if (Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue) {
    Write-Host "Port 8000 is already in use - the backend may already be running. Not starting another."
    exit 1
}

$env:TRAFFICIQ_DB_PATH = "$root\data\trafficiq_demo.db"
$env:TRAFFICIQ_FRESHNESS_OVERRIDE_MINUTES = "2000"

$p = Start-Process -FilePath "$root\venv\Scripts\uvicorn.exe" -ArgumentList "backend.main:app","--port","8000" -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput "$root\data\demo_backend.out.log" -RedirectStandardError "$root\data\demo_backend.err.log" -PassThru

Write-Host "Demo backend started (PID $($p.Id)) - http://127.0.0.1:8000/api/status"
