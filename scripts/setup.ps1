[CmdletBinding()]
param(
    [ValidateSet('Auto','MCP','CLI')][string] $Client = 'Auto',
    [switch] $InstallToSwitch
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    if ($Client -eq 'Auto') {
        $Client = 'MCP'
    }
    Write-Host "NX-PortBridge host mode $Client"
    $python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
    if ($Client -ne 'CLI') {
        if (!(Test-Path '.venv\Scripts\python.exe')) {
            & $python -m venv .venv
            if ($LASTEXITCODE) { throw 'Python venv failed' }
        }
        $python = (Resolve-Path '.venv\Scripts\python.exe').Path
        & $python -m pip install --disable-pip-version-check -r requirements.txt
        if ($LASTEXITCODE) { throw 'MCP SDK installation failed' }
        & $python -m portbridge config --export
        if ($LASTEXITCODE) { throw 'MCP configuration export failed' }
        & $python tests\mcp_smoke.py
        if ($LASTEXITCODE) { throw 'MCP self-test failed' }
    }
    if ($InstallToSwitch) {
        if (!(Test-Path 'build\exefs.nsp') -or !(Test-Path 'build\NX-PortBridge.nro') -or
            !(Test-Path 'build\probe.nro')) {
            & $python -m portbridge build
            if ($LASTEXITCODE) { throw 'Cross-build failed' }
        }
        & $python -m portbridge install
        if ($LASTEXITCODE) { throw 'DBI installation or verification failed' }
    }
    if (Test-Path '.local\pair.bin') {
        & $python -m portbridge guard auto
        if ($LASTEXITCODE) { throw 'Windows power guard failed to start' }
    }
    & $python -m portbridge doctor
    if ($LASTEXITCODE) { throw 'Host diagnostics failed' }
} finally {
    Pop-Location
}
