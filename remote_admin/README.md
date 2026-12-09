# Remote Admin API

The Windows host exposes an authenticated API on `127.0.0.1:8787`. Use Cloudflare Tunnel to reach it from an Android phone over HTTPS from another network.

1. Copy the values from `.env.remote.example` into the project `.env`.
2. Replace `REMOTE_ADMIN_TOKEN` with a long random secret.
3. Install and authenticate `cloudflared`.
4. Start `start_remote_api.ps1`.
5. Start `start_cloudflare_tunnel.ps1` and copy the generated HTTPS URL.
6. Enter that URL and token in the Android app.

For a stable hostname, use a named Cloudflare Tunnel route to `http://127.0.0.1:8787`.
