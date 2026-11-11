# Resume missing local paper-only workers when the dashboard is already open.
# Match the checkout's venv parent process to avoid duplicate data sockets.
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonExe = [System.IO.Path]::GetFullPath((Join-Path $projectRoot '.venv\Scripts\python.exe'))
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw 'The project Python environment is missing.'
}

$workers = @(
    @{ Name = 'NSE Session'; Arguments = '-m india_trader session-runtime run --interval 15' },
    @{ Name = 'NIFTY 500'; Arguments = '-m india_trader.nifty500_universe run --interval 3600' },
    @{ Name = 'Full Feed'; Arguments = '-m india_trader.full_rotation_bridge run --dwell 30' },
    @{ Name = 'Database'; Arguments = '-m india_trader deploy database' },
    @{ Name = 'Orchestrator'; Arguments = '-m india_trader deploy orchestrator' },
    @{ Name = 'Scanner'; Arguments = '-m india_trader deploy worker scanner --event-driven' },
    @{ Name = 'AI Committee'; Arguments = '-m india_trader deploy worker committee --event-driven' },
    @{ Name = 'Intraday Paper'; Arguments = '-m india_trader deploy worker paper --event-driven' },
    @{ Name = 'Swing Protection'; Arguments = '-m india_trader swing-protection run --interval 15' },
    @{ Name = 'Positional Protection'; Arguments = '-m india_trader positional-protection run --interval 15' },
    @{ Name = 'Overnight'; Arguments = '-m india_trader deploy worker overnight --event-driven' },
    @{ Name = 'Overnight Universe'; Arguments = '-m india_trader overnight-universe run' },
    @{ Name = 'Notifications'; Arguments = '-m india_trader deploy notifications --event-driven' }
)

$processes = @(Get-CimInstance Win32_Process -Filter "name = 'python.exe'")
foreach ($worker in $workers) {
    $matches = @($processes | Where-Object {
        $_.ExecutablePath -eq $pythonExe -and
        $_.CommandLine -like "*$($worker.Arguments)*"
    })
    if ($matches.Count -gt 1) {
        throw "Duplicate $($worker.Name) worker processes found; review them before starting more."
    }
    if ($matches.Count -eq 1) {
        Write-Output "$($worker.Name): already running"
        continue
    }
    if (@($processes | Where-Object { $_.CommandLine -like "*$($worker.Arguments)*" }).Count) {
        throw "$($worker.Name) has an unmatched running process; refusing a duplicate."
    }
    $started = Start-Process -FilePath $pythonExe -ArgumentList $worker.Arguments `
        -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
    Write-Output "$($worker.Name): started (PID $($started.Id))"
}
