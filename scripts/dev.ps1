# Start the CSP locally with the in-memory database, synthetic seed and the fake CRM client.
# Usage: ./scripts/dev.ps1 [-Port 8100]
param([int]$Port = 8100)
$root = Split-Path -Parent $PSScriptRoot
& "$root\.venv\Scripts\python.exe" -m uvicorn --factory csp.web.app:get_app --app-dir "$root\src" --port $Port --reload
