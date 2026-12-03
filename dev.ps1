<#
.SYNOPSIS
    One-command development launcher for RepoChat (FastAPI Web Server + Background Worker).
.DESCRIPTION
    Starts the background indexing worker (run_worker.py) and the FastAPI Uvicorn server
    together, cleanly stopping the worker when Uvicorn exits.
#>

$ErrorActionPreference = "Stop"
$PythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment not found at $PythonExe. Run setup first."
    exit 1
}

Write-Host "Starting RepoChat Background Worker..." -ForegroundColor Cyan
$WorkerProc = Start-Process -FilePath $PythonExe -ArgumentList "run_worker.py" -WorkingDirectory $PSScriptRoot -NoNewWindow -PassThru

try {
    Write-Host "Starting RepoChat Web Server at http://127.0.0.1:8000 ..." -ForegroundColor Green
    & $PythonExe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
}
finally {
    if ($WorkerProc -and -not $WorkerProc.HasExited) {
        Write-Host "`nStopping Background Worker (PID $($WorkerProc.Id))..." -ForegroundColor Yellow
        Stop-Process -Id $WorkerProc.Id -Force -ErrorAction SilentlyContinue
    }
}
