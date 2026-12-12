# Runs one action on the OfflineMMO server for Compabot's /mmo commands.
# The server is started by Start-Server.bat in its folder, a loop that starts it again when it closes.
param([Parameter(Mandatory)][ValidateSet('Status', 'Start', 'Stop', 'Backup')][string]$Action)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $env:OFFLINEMMO_ROOT
$backups = $env:OFFLINEMMO_BACKUPS
$exe = Join-Path $root 'OfflineMMO\Binaries\Win64\OfflineMMOServer.exe'
$bat = Join-Path $root 'Start-Server.bat'

function Get-Server { Get-Process OfflineMMOServer -ErrorAction SilentlyContinue | Where-Object Path -eq $exe | Select-Object -First 1 }
function Get-Loop { Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" | Where-Object { $_.CommandLine -like "*$bat*" } }
function Backup-Characters {
    $saves = Join-Path $root 'OfflineMMO\Saved\SaveGames'
    if (-not (Get-ChildItem $saves -Filter *.sav -ErrorAction SilentlyContinue)) { 'There are no characters to back up yet.'; return }
    New-Item -ItemType Directory -Force $backups | Out-Null
    $zip = Join-Path $backups "Characters-$(Get-Date -Format yyyyMMdd-HHmmss).zip"
    Compress-Archive -Path (Join-Path $saves '*') -DestinationPath $zip
    "Characters backed up to $zip."
}

switch ($Action) {
    'Status' {
        # One line of JSON
        $p = Get-Server
        if (-not $p) { [pscustomobject]@{ running = $false; loop = [bool](Get-Loop) } | ConvertTo-Json -Compress; break }
        [pscustomobject]@{ running = $true; loop = [bool](Get-Loop)
            started = [DateTimeOffset]::new($p.StartTime).ToUnixTimeSeconds()
            ready = [bool](Get-NetUDPEndpoint -OwningProcess $p.Id -ErrorAction SilentlyContinue) } | ConvertTo-Json -Compress
    }
    'Start' {
        if ((Get-Server) -or (Get-Loop)) { 'The OfflineMMO server is already running.'; break }
        Start-Process -FilePath $bat -WorkingDirectory $root
        'Started the OfflineMMO server.'
    }
    'Stop' {
        # The loop first, or it would start the server again
        Get-Loop | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
        $p = Get-Server
        if (-not $p) { 'The OfflineMMO server was not running.'; break }
        $closed = $p.MainWindowHandle -ne 0 -and $p.CloseMainWindow() -and $p.WaitForExit(20000)
        if (-not $closed) {
            Stop-Process -Id $p.Id -Force
            if (-not $p.WaitForExit(10000)) { throw 'The server did not close.' }
            'The server did not close by itself, so it was ended.'
        }
        'The OfflineMMO server is closed.'
        Backup-Characters
    }
    'Backup' { Backup-Characters }
}
