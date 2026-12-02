# V6 gate: static contract tests (pytest) + offline behavioural eval (evals --offline)
# Usage: powershell -ExecutionPolicy Bypass -File scripts/check.ps1 [-SkipEval]
# Exit codes: 0 pass; 1 gate failed; 2 environment unavailable (ollama not running)
# NOTE: keep this file ASCII-only; Windows PowerShell 5.1 misparses UTF-8 without BOM.

param([switch]$SkipEval)

$ErrorActionPreference = "Stop"
$python = ".venv/Scripts/python.exe"

Write-Host "[1/2] pytest (prompt + tool contract)" -ForegroundColor Cyan
& $python -m pytest -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "static gate FAILED" -ForegroundColor Red
    exit 1
}

if ($SkipEval) {
    Write-Host "behavioural eval skipped (-SkipEval)" -ForegroundColor Yellow
    exit 0
}

Write-Host "[2/2] probing model service" -ForegroundColor Cyan
$ollamaHost = if ($env:OLLAMA_HOST) { $env:OLLAMA_HOST } else { "http://127.0.0.1:11434" }
try {
    Invoke-WebRequest -Uri "$ollamaHost/api/tags" -TimeoutSec 5 -UseBasicParsing | Out-Null
} catch {
    Write-Host "model service unreachable ($ollamaHost): behavioural eval skipped; static gate passed." -ForegroundColor Yellow
    exit 2
}

Write-Host "[2/2] offline behavioural eval" -ForegroundColor Cyan
$env:AGENT_EVAL_OFFLINE = "1"
& $python -m evals.run_eval
if ($LASTEXITCODE -ne 0) {
    Write-Host "behavioural gate FAILED" -ForegroundColor Red
    exit 1
}

Write-Host "all gates passed" -ForegroundColor Green
exit 0
