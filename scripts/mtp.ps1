[CmdletBinding()]
param(
    [ValidateSet('detect','install','state','data','send','diagnostics')] [string] $Action,
    [string] $Path
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$shell = New-Object -ComObject Shell.Application
function Find-Device([string] $Product) {
    $items = @($shell.NameSpace(17).Items() | Where-Object {
        !$_.IsFileSystem -and !$_.IsLink -and $_.Path -match "usb#vid_057e&pid_$Product#"
    })
    if ($items.Count -gt 1) { throw 'Multiple matching Switch consoles. Connect one console.' }
    if ($items.Count) { return $items[0] }
}
function Find-Item($Parent, [string] $Name) {
    if (!$Parent) { return }
    $hits = @($Parent.GetFolder.Items() | Where-Object { $_.Name -ieq $Name })
    if ($hits.Count -gt 1) { throw "Ambiguous MTP item $Name" }
    if ($hits.Count) { return $hits[0] }
}
function Find-Bridge {
    $dev = Find-Device '4000'
    if ($dev) {
        $items = @($dev.GetFolder.Items() | Where-Object { $_.IsFolder -and $_.Name -match '^PortBridge(\s*\(.*\))?$' })
        if ($items.Count -eq 1) { return $items[0] }
    }
}
function Get-Card {
    $device = Find-Device '201d'
    $card = Find-Item $device '1: SD Card'
    if (!$card) { throw 'Open DBI > Run MTP responder on Switch' }
    return $card
}
function Receive-File($Item, $Destination, [long] $Limit) {
    if (!$Item -or $Item.IsFolder) { throw 'MTP object unavailable' }
    $length = [long]$Item.ExtendedProperty('System.Size')
    if ($length -lt 1 -or $length -gt $Limit) { throw 'Unexpected MTP object length' }
    [void][IO.Directory]::CreateDirectory($Destination)
    $target = Join-Path $Destination $Item.Name
    if ([IO.File]::Exists($target)) { throw "Destination occupied" }
    $shell.NameSpace($Destination).CopyHere($Item,1556)
    $deadline = [DateTime]::UtcNow.AddSeconds(35)
    do {
        if ([IO.File]::Exists($target) -and (Get-Item -LiteralPath $target).Length -eq $length) {
            try {
                $stream = [IO.File]::Open($target,'Open','Read','None')
                $stream.Dispose()
                return $target
            } catch [IO.IOException] {}
        }
        Start-Sleep -Milliseconds 80
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Incomplete MTP read'
}
function Install-Folder($Parent, [string] $Source, [string[]] $Names) {
    if (!$Parent) { throw 'Destination directory missing on the SD card' }
    $name = Split-Path $Source -Leaf
    $existing = Find-Item $Parent $name
    if (!$existing) { $Parent.GetFolder.CopyHere($Source,1556) }
    $checked = @()
    foreach ($file in $Names) {
        $from = Join-Path $Source $file
        $deadline = [DateTime]::UtcNow.AddSeconds(45)
        do {
            $folder = Find-Item $Parent $name
            $item = Find-Item $folder $file
            if ($item -and [long]$item.ExtendedProperty('System.Size') -eq (Get-Item -LiteralPath $from).Length) { break }
            if ($existing) { throw "Different existing $name/$file. No files replaced." }
            Start-Sleep -Milliseconds 250
        } while ([DateTime]::UtcNow -lt $deadline)
        if (!$item) { throw "Missing $name/$file" }
        $dest = Join-Path $Path "readback/$name"
        $local = Receive-File $item $dest 8388608
        if ((Get-FileHash -LiteralPath $local).Hash -ne (Get-FileHash -LiteralPath $from).Hash) {
            throw "Hash mismatch for $name/$file"
        }
        $checked += "$name/$file"
    }
    return $checked
}
if ($Action -eq 'detect') {
    if (Find-Bridge) { 'bridge' } elseif (Find-Device '201d') { 'dbi' } else { 'offline' }
    return
}
if ($Action -in 'install','diagnostics') {
    $card = Get-Card
    $apps = Find-Item $card 'switch'
    if ($Action -eq 'diagnostics') {
        $folder = Find-Item $apps 'NX-PortBridge'
        foreach ($name in @('service.txt','last','running','ready')) {
            $file = Find-Item $folder $name
            if ($file) { Receive-File $file $Path 2048 }
        }
        return
    }
    $contents = Find-Item (Find-Item $card 'atmosphere') 'contents'
    Install-Folder $contents (Join-Path $Path 'atmosphere/contents/4200000050425247') @('exefs.nsp')
    Install-Folder $apps (Join-Path $Path 'switch/NX-PortBridge') @('NX-PortBridge.nro','pair.bin')
    return
}
$bridge = Find-Bridge
if (!$bridge) { throw 'USB service unavailable. Launch NX-PortBridge in Application Mode.' }
if ($Action -eq 'send') {
    $name = Split-Path $Path -Leaf
    if ($name -cnotmatch '^[a-f0-9]{32}\.bin$' -or (Get-Item -LiteralPath $Path).Length -gt 536870912) {
        throw 'Invalid transfer file'
    }
    # Keep COM objects and the source alive until the device consumes the command.
    $bridge.GetFolder.CopyHere($Path,1556)
    $deadline = [DateTime]::UtcNow.AddSeconds(180)
    $tmp = Split-Path $Path -Parent
    do {
        Start-Sleep -Milliseconds 350
        $probe = Join-Path $tmp ([guid]::NewGuid().ToString('N'))
        $state = Receive-File (Find-Item $bridge 'state.bin') $probe 1024
        $raw = [IO.File]::ReadAllBytes($state)
        if ([Text.Encoding]::ASCII.GetString($raw,0,992).Contains($name.Substring(0,32))) {
            Write-Output $state
            return
        }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'No acknowledgement from USB service'
}
Receive-File (Find-Item $bridge "$Action.bin") $Path 1048576
