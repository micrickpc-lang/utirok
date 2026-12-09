$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$cloudflared = Get-Command cloudflared -ErrorAction SilentlyContinue
if (-not $cloudflared) { throw "cloudflared.exe not found. Install Cloudflare Tunnel first." }
& $cloudflared.Source tunnel --url http://127.0.0.1:8787
