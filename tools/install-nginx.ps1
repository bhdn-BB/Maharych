[CmdletBinding()]
param([string]$Version = '1.31.7')
$ErrorActionPreference = 'Stop'
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Use a numeric nginx version.' }
$repoRoot = Split-Path $PSScriptRoot -Parent
$destination = Join-Path $repoRoot '.tools/nginx'
$binary = Join-Path $destination "nginx-$Version/nginx.exe"
if (Test-Path -LiteralPath $binary) { Write-Output $binary; exit 0 }
New-Item -ItemType Directory -Force -Path $destination | Out-Null
$archive = Join-Path $destination "nginx-$Version.zip"
Invoke-WebRequest -Uri "https://nginx.org/download/nginx-$Version.zip" -OutFile $archive
Expand-Archive -LiteralPath $archive -DestinationPath $destination -Force
if (-not (Test-Path -LiteralPath $binary)) { throw 'nginx.exe missing after extraction.' }
Write-Output $binary
