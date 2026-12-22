param([switch]$SkipInstall)

$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$Frontend = Join-Path $ProjectRoot 'frontend'
$Python = Join-Path $ProjectRoot '.venv/Scripts/python.exe'
$env:UV_CACHE_DIR = Join-Path $ProjectRoot '.cache/uv'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $ProjectRoot '.tools/python'
$env:npm_config_cache = Join-Path $ProjectRoot '.cache/npm'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $ProjectRoot '.cache/chromium'

Push-Location -LiteralPath $ProjectRoot
try {
    $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $busyPort = $listeners | Where-Object { $_.Port -in 5173,8000 } | Select-Object -First 1
    if ($busyPort) { throw "Port $($busyPort.Port) is already in use. Stop that listener and start Spec2QA again." }
    if (!(Test-Path -LiteralPath '.env')) {
        Copy-Item -LiteralPath '.env.example' -Destination '.env'
        Write-Host 'Created .env. Set DEEPSEEK_API_KEY to run live model tasks.'
    }
    if (!$SkipInstall) {
        $null = Get-Command uv -ErrorAction Stop
        uv sync --locked
        if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
        npm.cmd --prefix frontend ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
        npm.cmd --prefix frontend run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
        & $Python -E -X utf8 -m playwright install chromium
        if ($LASTEXITCODE -ne 0) { throw 'Chromium installation failed.' }
    }

    if (!(Test-Path -LiteralPath $Python) -or !(Test-Path -LiteralPath 'frontend/dist/index.html') -or
        !(Test-Path -LiteralPath 'frontend/node_modules/vite/bin/vite.js')) {
        throw 'Dependencies or the frontend build are missing. Run start.ps1 without -SkipInstall.'
    }
    $null = New-Item -ItemType Directory -Path (Join-Path $ProjectRoot 'data') -Force
    $Node = (Get-Command node.exe -ErrorAction Stop).Source
    $frontendProcess = Start-Process -FilePath $Node -WorkingDirectory $Frontend `
        -ArgumentList 'node_modules/vite/bin/vite.js','preview','--configLoader','runner' `
        -RedirectStandardOutput (Join-Path $ProjectRoot 'data/frontend.stdout.log') `
        -RedirectStandardError (Join-Path $ProjectRoot 'data/frontend.stderr.log') -WindowStyle Hidden -PassThru
    if ($frontendProcess.WaitForExit(1000)) {
        throw 'Frontend failed to start. See data/frontend.stderr.log.'
    }

    Write-Host 'Spec2QA V2.6.1'
    Write-Host 'Web:     http://127.0.0.1:5173'
    Write-Host 'Health:  http://127.0.0.1:8000/api/health'
    Write-Host 'API:     http://127.0.0.1:8000/docs'
    & $Python -E -X utf8 -m uvicorn agentflow.service:app --app-dir backend --host 127.0.0.1 --port 8000
    if ($LASTEXITCODE -ne 0) { throw 'The backend exited with an error.' }
} finally {
    if ($frontendProcess -and !$frontendProcess.HasExited) {
        Stop-Process -Id $frontendProcess.Id -ErrorAction SilentlyContinue
    }
    Pop-Location
}
