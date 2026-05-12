param(
  [string]$ProjectRoot = (Resolve-Path ".").Path,

  # Local-only recommended
  [ValidateScript({ $_ -match '^(127\.0\.0\.1|localhost):\d+$' })]
  [string]$OllamaHost = "localhost:11434",

  [int]$StartupTimeoutSec = 45,

  # Enabled by default: disable cloud features in Ollama.
  [bool]$StrictOffline = $true,

  [string]$ChatModel = $env:OLLAMA_MODEL,
  [string]$EmbedModel = $env:OLLAMA_EMBED_MODEL,

  [bool]$UseReload = $false,
  [string]$ApiHost = "127.0.0.1",
  [int]$ApiPort = 8000
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ApiBase = "http://$OllamaHost"

if (-not $ChatModel) { $ChatModel = "qwen2.5:7b" }
if (-not $EmbedModel) { $EmbedModel = "nomic-embed-text" }

function Test-Ollama {
  try {
    Invoke-RestMethod -Uri "$ApiBase/api/tags" -TimeoutSec 2 | Out-Null
    return $true
  } catch {
    return $false
  }
}

function Wait-Ollama([int]$TimeoutSec) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  while ($sw.Elapsed.TotalSeconds -lt $TimeoutSec) {
    if (Test-Ollama) { return $true }
    Start-Sleep -Milliseconds 500
  }
  return $false
}

function Set-OllamaPerfDefaults {
  # Portable defaults: CPU-only, iGPU, dGPU without vendor lock.
  if (-not $env:OLLAMA_NUM_PARALLEL) {
    $cpu = [Environment]::ProcessorCount
    $autoParallel = [Math]::Max(1, [Math]::Min(4, [int][Math]::Ceiling($cpu / 4.0)))
    $env:OLLAMA_NUM_PARALLEL = "$autoParallel"
  }

  if (-not $env:OLLAMA_FLASH_ATTENTION) {
    $env:OLLAMA_FLASH_ATTENTION = "1"
  }

  if (-not $env:OLLAMA_MAX_QUEUE) {
    $env:OLLAMA_MAX_QUEUE = "1024"
  }

  if ($StrictOffline) {
    $env:OLLAMA_NO_CLOUD = "1"
  }
}

function Test-TcpPort([string]$HostName, [int]$Port, [int]$TimeoutMs = 2500) {
  try {
    $client = New-Object System.Net.Sockets.TcpClient
    $iar = $client.BeginConnect($HostName, $Port, $null, $null)
    $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
    if (-not $ok) {
      $client.Close()
      return $false
    }
    $client.EndConnect($iar) | Out-Null
    $client.Close()
    return $true
  } catch {
    return $false
  }
}

function Test-OllamaRegistryReachable {
  return (Test-TcpPort -HostName "registry.ollama.ai" -Port 443 -TimeoutMs 2500)
}

function Get-LocalModelNames {
  try {
    $json = Invoke-RestMethod -Uri "$ApiBase/api/tags" -TimeoutSec 3
    if (-not $json -or -not $json.models) { return @() }
    return @($json.models | ForEach-Object { "$($_.name)".Trim() } | Where-Object { $_ })
  } catch {
    return @()
  }
}

function Test-ModelPresent([string]$Wanted, [string[]]$LocalNames) {
  if (-not $Wanted) { return $true }
  $w = $Wanted.Trim().ToLowerInvariant()
  if (-not $w) { return $true }
  $wBase = $w.Split(':')[0]

  foreach ($n in $LocalNames) {
    if (-not $n) { continue }
    $name = $n.Trim().ToLowerInvariant()
    if (-not $name) { continue }
    if ($name -eq $w) { return $true }
    $nameBase = $name.Split(':')[0]
    if ($nameBase -eq $wBase) { return $true }
  }
  return $false
}

function Confirm-ModelAvailable([string]$ModelName, [string[]]$LocalNamesRef) {
  if (Test-ModelPresent -Wanted $ModelName -LocalNames $LocalNamesRef) {
    Write-Host "OK: modèle local présent: $ModelName" -ForegroundColor Green
    return $LocalNamesRef
  }

  Write-Host "Modèle manquant localement: $ModelName" -ForegroundColor Yellow

  if (-not (Test-OllamaRegistryReachable)) {
    throw "Mode strict offline: modèle '$ModelName' absent localement et Internet indisponible. Connecte Internet une fois pour le télécharger."
  }

  Write-Host "Téléchargement du modèle: $ModelName" -ForegroundColor Cyan
  & ollama pull $ModelName
  if ($LASTEXITCODE -ne 0) {
    throw "Echec du téléchargement du modèle '$ModelName' (exitcode=$LASTEXITCODE)."
  }

  $fresh = @()
  for ($i = 0; $i -lt 6; $i++) {
    $fresh = Get-LocalModelNames
    if (Test-ModelPresent -Wanted $ModelName -LocalNames $fresh) { break }
    Start-Sleep -Milliseconds 500
  }
  if (-not (Test-ModelPresent -Wanted $ModelName -LocalNames $fresh)) {
    throw "Le modèle '$ModelName' reste introuvable après téléchargement."
  }
  Write-Host "OK: modèle prêt: $ModelName" -ForegroundColor Green
  return $fresh
}

function Start-Or-Restart-OllamaIfNeeded {
  $ollamaExe = (Get-Command "ollama" -ErrorAction Stop).Source

  $logDir = Join-Path $env:LOCALAPPDATA "pst_viewer\logs"
  New-Item -ItemType Directory -Force -Path $logDir | Out-Null
  $logOut = Join-Path $logDir "ollama_serve.stdout.log"
  $logErr = Join-Path $logDir "ollama_serve.stderr.log"

  # En strict offline, on redémarre pour garantir OLLAMA_NO_CLOUD=1.
  if ($StrictOffline -and (Test-Ollama)) {
    Write-Host "Mode strict offline: redémarrage Ollama pour appliquer OLLAMA_NO_CLOUD=1..." -ForegroundColor Yellow
    Get-Process ollama -ErrorAction SilentlyContinue | Stop-Process -Force
    # fallback si Ollama tourne en service
    try { & sc.exe stop ollama | Out-Null } catch {}
    Start-Sleep -Milliseconds 700
  }

  if (-not (Test-Ollama)) {
    Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden `
      -RedirectStandardOutput $logOut -RedirectStandardError $logErr -PassThru | Out-Null

    if (-not (Wait-Ollama -TimeoutSec $StartupTimeoutSec)) {
      Write-Host "---- ollama_serve.stdout.log (tail) ----"
      Get-Content $logOut -Tail 80 -ErrorAction SilentlyContinue
      Write-Host "---- ollama_serve.stderr.log (tail) ----"
      Get-Content $logErr -Tail 80 -ErrorAction SilentlyContinue
      throw "Ollama ne répond pas sur $ApiBase après ${StartupTimeoutSec}s."
    }
    Write-Host "OK: Ollama démarré sur $ApiBase" -ForegroundColor Green
  } else {
    Write-Host "OK: Ollama déjà en ligne sur $ApiBase" -ForegroundColor Green
  }
}

Set-OllamaPerfDefaults
Start-Or-Restart-OllamaIfNeeded

$localModels = Get-LocalModelNames
$localModels = Confirm-ModelAvailable -ModelName $ChatModel -LocalNamesRef $localModels
$localModels = Confirm-ModelAvailable -ModelName $EmbedModel -LocalNamesRef $localModels

if ($StrictOffline) {
  Write-Host "Mode strict offline actif (OLLAMA_NO_CLOUD=1)." -ForegroundColor Green
}

# Start FastAPI (éviter --reload pendant tests Outlook COM)
Set-Location $ProjectRoot

$py = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

if ($UseReload) {
  & $py -m uvicorn main:app --reload --reload-dir $ProjectRoot --host $ApiHost --port $ApiPort
} else {
  & $py -m uvicorn main:app --host $ApiHost --port $ApiPort
}