param([switch]$Ollama)

$stopped = 0

$launchers = Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" |
    Where-Object {
        $_.CommandLine -like "*-File*start.ps1*" -and
        $_.CommandLine -notlike "*stop.ps1*"
    }
foreach ($p in $launchers) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    $stopped++
}
Write-Host "Launchers stopped: $stopped"

$bots = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*app.main*" }
$botCount = 0
foreach ($p in $bots) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    $botCount++
}
Write-Host "Bot processes stopped: $botCount"

$watchdogs = Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" |
    Where-Object { $_.CommandLine -like "*ollama_watchdog.ps1*" }
foreach ($p in $watchdogs) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Write-Host "Watchdogs stopped: $($watchdogs.Count)"

if ($Ollama) {
    $servers = Get-CimInstance Win32_Process -Filter "Name='ollama.exe'" |
        Where-Object { $_.CommandLine -like "*serve*" }
    foreach ($p in $servers) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Ollama servers stopped: $($servers.Count)"
}
