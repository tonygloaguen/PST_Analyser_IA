param(
  [string]$ChatModel  = $env:OLLAMA_MODEL,
  [string]$EmbedModel = $env:OLLAMA_EMBED_MODEL
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Test-Ollama {
  $cmd = Get-Command "ollama" -ErrorAction SilentlyContinue
  if (-not $cmd) { throw "Ollama CLI introuvable. Installe Ollama puis relance." }
}

function Invoke-OllamaPull([string]$Name) {
  Write-Host "Pull model: $Name" -ForegroundColor Cyan
  & ollama pull $Name
  if ($LASTEXITCODE -ne 0) { throw "Échec: ollama pull $Name (exitcode=$LASTEXITCODE)" }
}

Test-Ollama

if (-not $ChatModel)  { $ChatModel  = "mistral:latest" }
if (-not $EmbedModel) { $EmbedModel = "nomic-embed-text" }  # recommandé

Invoke-OllamaPull $ChatModel
Invoke-OllamaPull $EmbedModel

Write-Host "OK: modèles prêts." -ForegroundColor Green
Write-Host "  Chat :  $ChatModel"
Write-Host "  Embed:  $EmbedModel"