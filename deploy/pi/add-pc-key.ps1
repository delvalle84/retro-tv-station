# Lets this PC log in to the Pi without a password (asks for the Pi password one last time).
# Undo: on the Pi, delete the line ending "retrotv-station-pc" from ~/.ssh/authorized_keys.
# Usage: .\add-pc-key.ps1 -Pi you@retrotv.local
param([Parameter(Mandatory = $true)][string]$Pi)

$pub = Join-Path $env:USERPROFILE ".ssh\id_ed25519.pub"
if (-not (Test-Path $pub)) { Write-Error "No key at $pub"; exit 1 }
$key = (Get-Content -Raw $pub).Trim()
$key | ssh $Pi "mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && cat >> ~/.ssh/authorized_keys"
if ($LASTEXITCODE -eq 0) { "Key added. Testing..."; ssh -o BatchMode=yes $Pi "echo Passwordless login works on `$(hostname)" }
