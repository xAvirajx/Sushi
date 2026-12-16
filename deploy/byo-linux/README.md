# Project Sushi — BYO Linux Split Deployment (`SUSHI_MODE=split`)

Run Sushi's core PWA server, SQLite WAL+FTS5 memory, and LLM router on any always-on Linux host (`systemd`), exposing `127.0.0.1:8090` strictly over Tailscale Serve or a Cloudflare Tunnel (zero Docker, zero Ansible, zero public port exposure).

## 1. Install Prerequisites

- Python `>=3.12` and [`uv`](https://docs.astral.sh/uv/)
- Dedicated unprivileged service user and directory:

```bash
sudo useradd --system --create-home --home-dir /opt/sushi --shell /usr/sbin/nologin sushi
sudo -u sushi git clone https://github.com/xAvirajx/Sushi.git /opt/sushi
cd /opt/sushi
sudo -u sushi uv sync --no-dev
```

## 2. Configure `/opt/sushi/.env`

Copy `.env.example` to `/opt/sushi/.env` (`chmod 600`) and set:

```dotenv
SUSHI_MODE=split
SUSHI_APP_SECRET=<strong-random-secret>
GEMINI_API_KEY=<your-google-ai-studio-key>
GROQ_API_KEY=<your-groq-key>
NTFY_TOPIC=<your-private-ntfy-topic>
```

## 3. Install & Start `sushi.service`

`deploy/byo-linux/sushi.service` binds strictly to `127.0.0.1:8090`, reads `/opt/sushi/.env` via `EnvironmentFile=`, restarts automatically (`Restart=on-failure`), and enforces `MemoryMax=1536M` (`MemoryHigh=1024M`).

```bash
sudo cp /opt/sushi/deploy/byo-linux/sushi.service /etc/systemd/system/sushi.service
sudo systemctl daemon-reload
sudo systemctl enable --now sushi.service
sudo systemctl status sushi.service
```

## 4. Expose Over HTTPS (Tailscale Serve or Cloudflare Tunnel)

- **Tailscale Serve (recommended private tailnet HTTPS):**
  ```bash
  sudo tailscale serve --bg http://127.0.0.1:8090
  ```
- **Cloudflare Tunnel (`cloudflared`):**
  ```bash
  cloudflared tunnel --url http://127.0.0.1:8090
  ```

## 5. Verify

```bash
NO_PROXY=127.0.0.1,localhost curl -fsS http://127.0.0.1:8090/api/health
```
