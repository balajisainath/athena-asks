<#
.SYNOPSIS
  Build and run Athena Asks in a Podman pod (Windows / PowerShell).

.EXAMPLE
  .\deploy\podman\run-pod.ps1 -Build                 # app only; uses Ollama on the Windows host
  .\deploy\podman\run-pod.ps1 -Build -WithOllama     # app + Ollama container in the same pod
  .\deploy\podman\run-pod.ps1 -Remove                # stop and delete the pod

.NOTES
  Secrets: every file in .\secrets (for example .\secrets\anthropic-api-key) becomes a Podman secret
  and is mounted read-only at /run/secrets/<name> inside the app container. Nothing is baked into the image.

  Ollama on the Windows host: Podman's VM reaches it at host.containers.internal. Ollama listens on
  127.0.0.1 by default, so set the user environment variable OLLAMA_HOST=0.0.0.0 and restart Ollama,
  or use -WithOllama.
#>
param(
    [string]$Image = "localhost/news-mentor:dev",
    [string]$Pod = "news-mentor",
    [int]$Port = 8000,
    [string]$Extras = "anthropic",
    [string]$AppEnv = "container",
    [string]$OllamaModel = "gemma2:2b",
    [switch]$Build,
    [switch]$WithOllama,
    [switch]$Remove
)

$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$secretsDir = Join-Path $root "secrets"

function Invoke-Podman {
    & podman @args
    if ($LASTEXITCODE -ne 0) { throw "podman $($args -join ' ') failed with exit code $LASTEXITCODE" }
}

podman pod exists $Pod
if ($LASTEXITCODE -eq 0) {
    Write-Host "Removing existing pod '$Pod'..."
    Invoke-Podman pod rm --force $Pod | Out-Null
}
if ($Remove) { Write-Host "Pod '$Pod' removed."; return }

if ($Build) {
    Write-Host "Building $Image (extras: $Extras)..."
    Invoke-Podman build --format docker --build-arg "EXTRAS=$Extras" -t $Image $root
}

Invoke-Podman pod create --name $Pod --publish "${Port}:8000" | Out-Null

$secretArgs = @()
if (Test-Path $secretsDir) {
    Get-ChildItem $secretsDir -File | Where-Object { $_.Name -notmatch '^(README|\.)' } | ForEach-Object {
        $name = [IO.Path]::GetFileNameWithoutExtension($_.Name)
        if ($_.Extension -ne ".txt") { $name = $_.Name }
        Invoke-Podman secret create --replace $name $_.FullName | Out-Null
        $secretArgs += @("--secret", $name)
        Write-Host "  secret: $name"
    }
}

$ollamaUrl = "http://host.containers.internal:11434/v1"
if ($WithOllama) {
    Invoke-Podman run --detach --pod $Pod --name "$Pod-ollama" --volume "news-mentor-ollama:/root/.ollama" `
        docker.io/ollama/ollama:latest | Out-Null
    $ollamaUrl = "http://localhost:11434/v1"
    Write-Host "Pulling $OllamaModel into the pod's Ollama (first run downloads ~1.6 GB)..."
    Start-Sleep -Seconds 3
    Invoke-Podman exec "$Pod-ollama" ollama pull $OllamaModel
}

Invoke-Podman run --detach --pod $Pod --name "$Pod-app" `
    --env "APP_ENV=$AppEnv" --env "NM__LLM__PROVIDERS__OLLAMA__BASE_URL=$ollamaUrl" `
    --read-only --tmpfs /tmp --security-opt no-new-privileges --cap-drop ALL `
    @secretArgs $Image | Out-Null

Write-Host ""
Write-Host "Athena Asks is starting at http://localhost:$Port"
Write-Host "  health : podman healthcheck run $Pod-app   (or GET /readyz)"
Write-Host "  logs   : podman logs -f $Pod-app"
Write-Host "  models : podman exec $Pod-app python -m app.cli models"
Write-Host "  stop   : .\deploy\podman\run-pod.ps1 -Remove"
