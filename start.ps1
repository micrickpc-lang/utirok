$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$OLLAMA_EXE = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
$RESTART_DELAY = 5
$LOG_DIR = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $LOG_DIR | Out-Null

$mutex = New-Object System.Threading.Mutex($false, "Global\UtirokLauncher")
if (-not $mutex.WaitOne(0)) {
    Write-Host "Utirok is already running."
    Write-Host "Use Stop Utirok.bat first if you want to restart it."
    Start-Sleep -Seconds 3
    exit 1
}

function Get-EnvValue([string]$name, [string]$default = "") {
    if (-not (Test-Path ".env")) { return $default }
    foreach ($line in Get-Content ".env" -Encoding UTF8) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) { continue }
        $parts = $trimmed.Split("=", 2)
        if ($parts[0].Trim() -eq $name) {
            return $parts[1].Trim().Trim('"').Trim("'")
        }
    }
    return $default
}

function Test-Ollama {
    $out = & curl.exe -s --max-time 3 "http://127.0.0.1:11434/api/version" 2>$null
    return ($LASTEXITCODE -eq 0 -and $out -match "version")
}

function Get-OllamaTags {
    return (& curl.exe -s --max-time 5 "http://127.0.0.1:11434/api/tags" 2>$null)
}

function Resolve-Ollama {
    if (Test-Path $OLLAMA_EXE) { return $OLLAMA_EXE }
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Start-Ollama([string]$exe) {
    Write-Host "Starting Ollama server..."
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{ CommandLine = '"' + $exe + '" serve' } | Out-Null
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Ollama) { return $true }
    }
    return $false
}

Write-Host ""
Write-Host "  Utirok - local AI chat for Telegram"
Write-Host "  -------------------------------------------"

if (-not (Test-Ollama)) {
    $ollama = Resolve-Ollama
    if (-not $ollama) {
        Write-Host "Ollama not found. Install it from https://ollama.com and run again."
        exit 1
    }
    if (-not (Start-Ollama $ollama)) {
        Write-Host "Ollama did not start in 30 seconds. Start it manually and retry."
        exit 1
    }
} else {
    Write-Host "Ollama: already running"
}

$watchdog = Start-Process -FilePath "powershell.exe" `
    -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", `
        (Join-Path $root "tools\ollama_watchdog.ps1") `
    -WindowStyle Hidden -PassThru

$model = Get-EnvValue "LLM_MODEL" "neohorse-4b"
if ((Get-OllamaTags) -notmatch [regex]::Escape($model.Split(":")[0])) {
    if (-not (Test-Path "tools\Modelfile")) {
        Write-Host "Model '$model' is missing and tools\Modelfile not found."
        exit 1
    }
    $fromLine = Select-String -Path "tools\Modelfile" -Pattern '^FROM\s+' | Select-Object -First 1
    $gguf = ""
    if ($fromLine) {
        $gguf = ($fromLine.Line -replace '^FROM\s+', "").Trim().Trim('"')
    }
    if ($gguf -and -not [System.IO.Path]::IsPathRooted($gguf)) {
        $gguf = Join-Path (Join-Path $root "tools") $gguf
    }
    if ($gguf -and -not (Test-Path $gguf)) {
        Write-Host "Model '$model' is not imported and GGUF file was not found:"
        Write-Host "  $gguf"
        Write-Host "Put the GGUF there or fix tools\Modelfile."
        exit 1
    }
    Write-Host "Importing model '$model' from tools\Modelfile (first run may take a minute)..."
    $ollama = Resolve-Ollama
    & $ollama create $model -f "tools\Modelfile"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Model import failed."
        exit 1
    }
} else {
    Write-Host "Model: $model"
}

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment..."
    $system = Get-Command python -ErrorAction SilentlyContinue
    if (-not $system) {
        Write-Host "Python 3.10+ not found. Install it from https://python.org."
        exit 1
    }
    & $system.Source -m venv ".venv"
}
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

& $py -c "import aiogram, aiohttp, dotenv" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing dependencies..."
    & $py -m pip install --disable-pip-version-check -q -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Dependency installation failed."
        exit 1
    }
}

if (-not (Get-EnvValue "BOT_TOKEN")) {
    Write-Host ""
    Write-Host "BOT_TOKEN is empty. Create a bot in @BotFather and put the token into .env"
    Write-Host "as BOT_TOKEN=123456789:AA... then run this file again."
    exit 1
}

$session = Join-Path $LOG_DIR ("utirok-" + (Get-Date -Format "yyyyMMdd") + ".log")
Write-Host "Bot: starting (log: $session)"
Write-Host "Press Ctrl+C or run Stop Utirok.bat to stop."
Write-Host ""

try {
    while ($true) {
        $started = Get-Date
        & $py -m app.main
        $code = $LASTEXITCODE
        $ran = ((Get-Date) - $started).TotalSeconds

        $stamp = "[{0}] exit code {1}, uptime {2:n0}s" -f (Get-Date -Format "HH:mm:ss"), $code, $ran
        Add-Content -Path $session -Value $stamp -Encoding UTF8

        if ($code -eq 0) {
            Write-Host "Bot stopped."
            break
        }
        Write-Host "$stamp - restarting in $RESTART_DELAY s..."
        Start-Sleep -Seconds $RESTART_DELAY
    }
} finally {
    if ($watchdog) { Stop-Process -Id $watchdog.Id -Force -ErrorAction SilentlyContinue }
    try { $mutex.ReleaseMutex() } catch { }
    Write-Host ""
    Write-Host "Utirok launcher finished."
}
