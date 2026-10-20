# Starts the frontend dev server (Vite on port 5173), detached and hidden so it keeps
# running after this window closes. Logs: data\demo_frontend.*.log
$root = $PSScriptRoot

if (Get-NetTCPConnection -State Listen -LocalPort 5173 -ErrorAction SilentlyContinue) {
    Write-Host "Port 5173 is already in use - the frontend may already be running. Not starting another."
    exit 1
}

$p = Start-Process -FilePath "cmd.exe" -ArgumentList '/c npm run dev -- --port 5173 --strictPort' -WorkingDirectory "$root\frontend" -WindowStyle Hidden -RedirectStandardOutput "$root\data\demo_frontend.out.log" -RedirectStandardError "$root\data\demo_frontend.err.log" -PassThru

Write-Host "Demo frontend started (PID $($p.Id)) - open http://localhost:5173/"
