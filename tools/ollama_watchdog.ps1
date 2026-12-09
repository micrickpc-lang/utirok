$ErrorActionPreference = "SilentlyContinue"

$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Force -Path $logDir | Out-Null }
$log = Join-Path $logDir "ollama-watchdog.log"

$exe = "C:\Users\Micrick\AppData\Local\Programs\Ollama\ollama.exe"
if (-not (Test-Path $exe)) {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { $exe = $cmd.Source } else { exit 1 }
}

$fails = 0
while ($true) {
    Start-Sleep -Seconds 30

    $launcher = Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" |
        Where-Object {
            $_.CommandLine -like "*-File*start.ps1*" -and
            $_.CommandLine -notlike "*ollama_watchdog*"
        }
    if (-not $launcher) { break }

    $out = & curl.exe -s --max-time 5 "http://127.0.0.1:11434/api/version" 2>$null
    if ($LASTEXITCODE -eq 0 -and $out -match "version") {
        $fails = 0
        continue
    }

    $fails++
    if ($fails -lt 2) { continue }

    $fails = 0
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $log -Value "[$stamp] Ollama не отвечает, перезапускаю" -Encoding UTF8
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{ CommandLine = '"' + $exe + '" serve' } | Out-Null
}
