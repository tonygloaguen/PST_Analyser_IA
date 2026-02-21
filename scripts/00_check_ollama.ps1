param(
  # Accepte "http://localhost:11434" ou "localhost:11434"
  [string]$BaseUrl = "http://localhost:11434",
  [int]$TimeoutSec = 3
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($BaseUrl -notmatch '^https?://') {
  $BaseUrl = "http://$BaseUrl"
}

Write-Host "Checking Ollama at $BaseUrl ..." -ForegroundColor Cyan

try {
  $json = Invoke-RestMethod -Uri "$BaseUrl/api/tags" -TimeoutSec $TimeoutSec

  $models = @()
  if ($json -and $json.models) { $models = @($json.models) }

  Write-Host "OK: HTTP 200" -ForegroundColor Green
  Write-Host "Models: $($models.Count)" -ForegroundColor Green

  $models |
    Select-Object name, modified_at, size |
    Sort-Object name |
    Format-Table -AutoSize

  exit 0
} catch {
  Write-Host "ERROR: Ollama not reachable at $BaseUrl" -ForegroundColor Red
  Write-Host $_.Exception.Message
  exit 1
}