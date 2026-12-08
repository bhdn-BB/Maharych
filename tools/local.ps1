[CmdletBinding()]
param(
    [ValidateSet('Init','Check','Migrate','BuildBackend','Backend','Voice','Worker','Frontend','NginxTest','Nginx','NginxStop')]
    [string]$Action = 'Check',
    [string]$Python = '',
    [string]$Node = '',
    [string]$Go = '',
    [string]$Nginx = ''
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$envFile = Join-Path $repoRoot 'deploy/local/.env'
$prefix = Join-Path $repoRoot 'tmp/native-nginx'

function Find-Tool([string]$Explicit, [string]$Command, [string]$Fallback = '') {
    if ($Explicit) { return (Get-Item -LiteralPath $Explicit).FullName }
    if ($Fallback -and (Test-Path -LiteralPath $Fallback)) { return (Get-Item -LiteralPath $Fallback).FullName }
    $found = Get-Command $Command -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    throw "Missing $Command. Install it or pass its explicit path; see docs/development/native-runbook.md."
}
function Invoke-Checked([string]$Binary, [string[]]$Arguments) {
    & $Binary @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE. See the preceding diagnostic." }
}
function New-Secret {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes)
}

if ($Action -eq 'Init') {
    if (Test-Path -LiteralPath $envFile) { throw 'deploy/local/.env already exists; left unchanged.' }
    $content = Get-Content -Raw -LiteralPath (Join-Path $repoRoot 'deploy/local/.env.example')
    $content = $content.Replace('JWT_SECRET=replace-with-a-random-secret', ('JWT_SECRET=' + (New-Secret)))
    $content = $content.Replace('NEXTAUTH_SECRET=replace-with-another-random-secret', ('NEXTAUTH_SECRET=' + (New-Secret)))
    [IO.File]::WriteAllText($envFile, $content, [Text.UTF8Encoding]::new($false))
    Write-Output 'Created deploy/local/.env. Set PostgreSQL credentials and provider keys locally.'
    exit 0
}

if ($Action -in @('NginxTest','Nginx','NginxStop')) {
    $binary = Find-Tool $Nginx 'nginx.exe' (Join-Path $repoRoot '.tools/nginx/nginx-1.31.7/nginx.exe')
    foreach ($part in @('logs','client_body_temp','proxy_temp','temp')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $prefix $part) | Out-Null
    }
    $prefixArg = $prefix.Replace('\','/') + '/'
    $config = (Join-Path $repoRoot 'deploy/nginx/nginx.conf').Replace('\','/')
    $nginxArgs = @('-p',$prefixArg,'-c',$config)
    if ($Action -eq 'NginxStop') { Invoke-Checked $binary ($nginxArgs + @('-s','quit')); exit 0 }
    Invoke-Checked $binary ($nginxArgs + @('-t'))
    if ($Action -eq 'Nginx') {
        if (Test-Path -LiteralPath (Join-Path $prefix 'logs/nginx.pid')) {
            throw 'A native nginx PID file exists. Stop this instance with -Action NginxStop before starting.'
        }
        # Native Windows nginx runs its own master/worker processes.
        Start-Process -FilePath $binary -ArgumentList @('-p',('"'+$prefixArg+'"'),'-c',('"'+$config+'"')) -WorkingDirectory $repoRoot -WindowStyle Hidden
        Write-Output 'Nginx started. Open http://localhost:8090 after upstream services are running.'
    }
    exit 0
}

if ($Action -eq 'Check') {
    Write-Output ('Local configuration exists: ' + (Test-Path -LiteralPath $envFile))
    foreach ($name in @('go','node','ffmpeg','psql','rabbitmq-diagnostics')) {
        Write-Output ($name + ': ' + [bool](Get-Command $name -ErrorAction SilentlyContinue))
    }
    $pythonCandidate = if ($Python) { $Python } else { Join-Path $repoRoot '.venv-local/Scripts/python.exe' }
    if (Test-Path -LiteralPath $pythonCandidate) { & $pythonCandidate --version }
    else { Write-Output 'Local Python venv missing. Create .venv-local (see runbook).' }
    foreach ($port in @(5432,5672,8000,50051,8080,3000,8090)) {
        $socket = [Net.Sockets.TcpClient]::new()
        try {
            $pending = $socket.BeginConnect('127.0.0.1',$port,$null,$null)
            $ready = $pending.AsyncWaitHandle.WaitOne(300)
            if ($ready) { $socket.EndConnect($pending) }
            Write-Output ("127.0.0.1:${port}: " + ($ready -and $socket.Connected))
        } catch { Write-Output "127.0.0.1:${port}: False" }
        finally { $socket.Dispose() }
    }
    exit 0
}

if (-not (Test-Path -LiteralPath $envFile)) { throw 'Run tools/local.ps1 -Action Init, then fill deploy/local/.env.' }
foreach ($line in Get-Content -LiteralPath $envFile) {
    if ($line -match '^\s*(#|$)') { continue }
    if ($line -notmatch '^\s*([A-Z_][A-Z0-9_]*)=(.*)$') { throw 'Invalid local env line. Use KEY=value; shell expansion is not supported.' }
    $key, $value = $Matches[1], $Matches[2].Trim()
    if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
        $value = $value.Substring(1,$value.Length-2)
    }
    [Environment]::SetEnvironmentVariable($key,$value,'Process')
}
$env:AUTH_TRUST_HOST = 'true'
$env:PYTHONDONTWRITEBYTECODE = '1'
if ($Action -in @('Backend','Voice','Worker','Migrate')) {
    foreach ($key in @('DB_HOST','DB_PORT','DB_USER','DB_PASSWORD','DB_NAME')) {
        if (-not [Environment]::GetEnvironmentVariable($key)) { throw "Missing $key in deploy/local/.env." }
    }
    if ($env:DB_PASSWORD -eq 'replace-with-your-local-postgres-password') { throw 'Set your actual local PostgreSQL password first.' }
    $user = [Uri]::EscapeDataString($env:DB_USER)
    $password = [Uri]::EscapeDataString($env:DB_PASSWORD)
    $database = [Uri]::EscapeDataString($env:DB_NAME)
    $scheme = if ($Action -in @('Voice','Migrate')) { 'postgresql+asyncpg' } else { 'postgresql' }
    $env:DATABASE_URL = "${scheme}://${user}:${password}@$($env:DB_HOST):$($env:DB_PORT)/$database"
}
switch ($Action) {
    'BuildBackend' {
        $binary = Find-Tool $Go 'go'
        New-Item -ItemType Directory -Force -Path (Join-Path $repoRoot 'tmp/native') | Out-Null
        Set-Location (Join-Path $repoRoot 'backend')
        Invoke-Checked $binary @('build','-o','../tmp/native/maharych-api.exe','./src/cmd/server')
    }
    'Backend' {
        Set-Location (Join-Path $repoRoot 'backend')
        $binary = Join-Path $repoRoot 'tmp/native/maharych-api.exe'
        if (-not (Test-Path -LiteralPath $binary)) { throw 'Run -Action BuildBackend first.' }
        Invoke-Checked $binary @()
    }
    'Frontend' {
        $binary = Find-Tool $Node 'node'
        Set-Location (Join-Path $repoRoot 'frontend')
        if (-not (Test-Path -LiteralPath 'node_modules/next/dist/bin/next')) { throw 'Install frontend dependencies with pnpm install --frozen-lockfile first.' }
        Invoke-Checked $binary @('node_modules/next/dist/bin/next','dev','--hostname','127.0.0.1','--port','3000')
    }
    default {
        $binary = Find-Tool $Python 'python' (Join-Path $repoRoot '.venv-local/Scripts/python.exe')
        # Verify venv executability; a stale Windows venv can point at a removed base Python.
        Invoke-Checked $binary @('--version')
        $env:PYTHONPATH = Join-Path $repoRoot 'voice_ai_service/src'
        Set-Location (Join-Path $repoRoot 'voice_ai_service')
        switch ($Action) {
            'Migrate' { Invoke-Checked $binary @('-m','alembic','-c','src/voice_ai_service/infrastructure/db/alembic.ini','upgrade','head') }
            'Voice' { Invoke-Checked $binary @('-m','uvicorn','voice_ai_service.main:app','--host','127.0.0.1','--port','8000') }
            'Worker' {
                Set-Location (Join-Path $repoRoot 'feedback_service')
                Invoke-Checked $binary @('worker.py')
            }
        }
    }
}
