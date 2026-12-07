# V7 weekly smoke: real Chrome + GitHub, 6 cases, results written to evals/results.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/smoke.ps1
# Exit codes: 0 pass; 1 smoke failed; 2 environment unavailable (ollama not running)
# NOTE: keep this file ASCII-only; Windows PowerShell 5.1 misparses UTF-8 without BOM.

$ErrorActionPreference = "Stop"
$python = ".venv/Scripts/python.exe"

$ollamaHost = if ($env:OLLAMA_HOST) { $env:OLLAMA_HOST } else { "http://127.0.0.1:11434" }
Write-Host "[1/2] probing model service" -ForegroundColor Cyan
try {
    Invoke-WebRequest -Uri "$ollamaHost/api/tags" -TimeoutSec 5 -UseBasicParsing | Out-Null
} catch {
    Write-Host "model service unreachable ($ollamaHost): smoke skipped." -ForegroundColor Yellow
    exit 2
}

Write-Host "[2/2] online smoke (6 cases)" -ForegroundColor Cyan
$env:AGENT_EVAL_OFFLINE = ""
& $python -m evals.run_eval
if ($LASTEXITCODE -ne 0) {
    Write-Host "smoke FAILED (threshold: 5/6)" -ForegroundColor Red
    exit 1
}

Write-Host "smoke passed" -ForegroundColor Green
exit 0
