# MGI Audit one-command installer for Windows PowerShell (5.1+)
# Usage: irm https://cdn.jsdelivr.net/gh/renengade/mgiaudit@main/scripts/install.ps1 | iex

function Fail([string]$Message) {
    Write-Host "[mgiaudit] ERROR: $Message" -ForegroundColor Red
    throw $Message
}

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
}

$repo = 'https://github.com/renengade/mgiaudit'
if ($env:MGIAUDIT_REPO) { $repo = ($env:MGIAUDIT_REPO).TrimEnd('/') }
$ref = 'main'
if ($env:MGIAUDIT_REF) { $ref = $env:MGIAUDIT_REF }
$installDir = Join-Path $HOME '.mgiaudit-install'
if ($env:MGIAUDIT_INSTALL_DIR) { $installDir = $env:MGIAUDIT_INSTALL_DIR }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail 'Docker is required. Install Docker Desktop (Linux containers) first: https://docs.docker.com/desktop/setup/install/windows-install/ (or run: winget install -e --id Docker.DockerDesktop)'
}

& docker info *> $null
if ($LASTEXITCODE -ne 0) {
    $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (Test-Path -LiteralPath $desktop) {
        Write-Host '[mgiaudit] Starting Docker Desktop...'
        Start-Process -FilePath $desktop
        $dockerReady = $false
        for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep -Seconds 2
            & docker info *> $null
            if ($LASTEXITCODE -eq 0) {
                $dockerReady = $true
                break
            }
        }
        if (-not $dockerReady) {
            Fail 'Docker Desktop did not become ready. Open Docker Desktop and retry.'
        }
    } else {
        Fail 'Docker daemon is not running. Start Docker Desktop (Linux containers) and retry.'
    }
}

& docker compose version *> $null
if ($LASTEXITCODE -ne 0) {
    Fail 'Docker Compose v2 is required. Update Docker Desktop or install the Compose plugin.'
}

$archiveUrl = "$repo/archive/$ref.zip"
$tempDir = Join-Path ([IO.Path]::GetTempPath()) ('mgiaudit-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
try {
    $zipPath = Join-Path $tempDir 'source.zip'
    $extractDir = Join-Path $tempDir 'extract'
    New-Item -ItemType Directory -Path $extractDir -Force | Out-Null
    Write-Host "[mgiaudit] Downloading $archiveUrl ..."
    try {
        Invoke-WebRequest -Uri $archiveUrl -OutFile $zipPath -UseBasicParsing -ErrorAction Stop
    } catch {
        Fail "Download failed: $($_.Exception.Message)"
    }
    try {
        if (Get-Command tar.exe -ErrorAction SilentlyContinue) {
            & tar.exe -xf $zipPath -C $extractDir
            if ($LASTEXITCODE -ne 0) { throw "tar.exe exited with code $LASTEXITCODE" }
        } else {
            Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force -ErrorAction Stop
        }
    } catch {
        Fail "Extract failed: $($_.Exception.Message)"
    }

    $sourceDir = Get-ChildItem -Path $extractDir -Directory | Select-Object -First 1
    if (-not $sourceDir) { Fail 'Downloaded archive is empty.' }
    if (-not (Test-Path -LiteralPath (Join-Path $sourceDir.FullName 'docker-compose.yml'))) {
        Fail 'docker-compose.yml not found in the downloaded archive.'
    }

    New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    Write-Host "[mgiaudit] Installing to $installDir ..."
    Get-ChildItem -Path $sourceDir.FullName -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $installDir -Recurse -Force
    }
} finally {
    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
}

$envFile = Join-Path $installDir '.env'
$envExample = Join-Path $installDir '.env.example'
if (-not (Test-Path -LiteralPath $envFile)) {
    if (-not (Test-Path -LiteralPath $envExample)) {
        Fail '.env.example not found in the downloaded archive.'
    }
    Copy-Item -LiteralPath $envExample -Destination $envFile
    Write-Host "[mgiaudit] Created $envFile (edit it to change port/auth settings)."
} else {
    Write-Host "[mgiaudit] Keeping existing $envFile."
}

$port = 8080
$portMatch = Select-String -Path $envFile -Pattern '^\s*MGIAUDIT_HTTP_PORT\s*=\s*([0-9]+)' | Select-Object -Last 1
if ($portMatch) {
    $port = [int]$portMatch.Matches[0].Groups[1].Value
}

Write-Host '[mgiaudit] Pulling published image...'
Push-Location -LiteralPath $installDir
try {
    & docker compose pull
    if ($LASTEXITCODE -ne 0) { Fail 'docker compose pull failed. Check access to ghcr.io/renengade/mgiaudit:latest.' }
    Write-Host '[mgiaudit] Starting containers...'
    & docker compose up -d
    if ($LASTEXITCODE -ne 0) { Fail 'docker compose up failed.' }
} finally {
    Pop-Location
}

Write-Host "[mgiaudit] Waiting for http://127.0.0.1:$port/api/health ..."
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:$port/api/health" -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        if ($response.StatusCode -eq 200) {
            $healthy = $true
            break
        }
    } catch {
    }
    Start-Sleep -Seconds 2
}

if (-not $healthy) {
    Push-Location -LiteralPath $installDir
    try {
        & docker compose logs --tail=100 app proxy sandbox
    } finally {
        Pop-Location
    }
    Fail "Service did not become healthy. Check: cd `"$installDir`"; docker compose logs -f app sandbox"
}

Write-Host ''
Write-Host "[mgiaudit] Ready: http://127.0.0.1:$port" -ForegroundColor Green
Write-Host "[mgiaudit] Install dir: $installDir"
Write-Host "[mgiaudit] Config: $envFile"
Write-Host "[mgiaudit] Logs: cd `"$installDir`"; docker compose logs -f app sandbox"
Write-Host "[mgiaudit] Stop: cd `"$installDir`"; docker compose down"
