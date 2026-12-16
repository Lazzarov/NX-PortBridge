[CmdletBinding()]
param([switch]$InstallToSwitch)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    if (!(Test-Path '.venv\Scripts\python.exe')) {
        python -m venv .venv
        if ($LASTEXITCODE) { throw 'Python venv failed' }
    }
    $python = (Resolve-Path '.venv\Scripts\python.exe').Path
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE) { throw 'MCP SDK installation failed' }
    if (!(Test-Path 'build\exefs.nsp')) {
        & $python -m portbridge build
        if ($LASTEXITCODE) { throw 'Cross-build failed' }
    }
    & $python tests\mcp_smoke.py
    if ($LASTEXITCODE) { throw 'MCP self-test failed' }
    codex mcp add nx-portbridge -- $python (Join-Path $root 'server.py')
    if ($LASTEXITCODE) { throw 'Codex registration failed' }
    & $python -m portbridge doctor
    if ($InstallToSwitch) {
        & $python -m portbridge install
        if ($LASTEXITCODE) { throw 'DBI installation or verification failed' }
    }
} finally {
    Pop-Location
}
