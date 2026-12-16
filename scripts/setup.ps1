[CmdletBinding()]
param(
    [ValidateSet('Auto','Codex','MCP','CLI')][string] $Client = 'Auto',
    [switch] $InstallToSwitch
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    if ($Client -eq 'Auto') {
        $Client = if (Get-Command codex -ErrorAction SilentlyContinue) { 'Codex' } else { 'MCP' }
    }
    if ($Client -eq 'Codex' -and !(Get-Command codex -ErrorAction SilentlyContinue)) {
        throw 'Codex CLI not found. Use -Client MCP for other clients or -Client CLI for terminal access.'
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
    if ($Client -eq 'Codex') {
        $server = Join-Path $root 'server.py'
        $current = codex mcp get nx-portbridge --json 2>$null
        if ($LASTEXITCODE -eq 0) {
            $entry = $current | ConvertFrom-Json
            if ($entry.transport.command -ne $python -or $entry.transport.args.Count -ne 1 -or
                $entry.transport.args[0] -ne $server -or !$entry.enabled) {
                throw 'A different or disabled nx-portbridge entry exists. Inspect it using codex mcp get nx-portbridge.'
            }
            Write-Host 'Codex already points to this installation.'
        } else {
            codex mcp add nx-portbridge -- $python $server
            if ($LASTEXITCODE) { throw 'Codex registration failed' }
        }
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
