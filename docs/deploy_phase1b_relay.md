# Phase 1B Deployment Guide — Forever-Free 24/7 Cloudflare Hybrid Relay (`SUSHI_MODE=hybrid`)

Deploy the permanent HTTPS PWA origin (`relay/`) on **Cloudflare Workers Free** + **Cloudflare D1 Free** paired with **Tailscale Personal Free Funnel** on your Windows 11 laptop (`₹0/month`).

---

## 1. Prerequisites

- Node.js `>= 20` and `npm`
- Tailscale Personal (Free) signed in on your Windows 11 laptop (`tailscale up`) with HTTPS & Funnel enabled in your Tailnet ACL/DNS settings
- Free API keys in `.env` (`GEMINI_API_KEY`, `GROQ_API_KEY`)
- Cloudflare account (Free plan — no credit card required for Workers Free + D1 Free)

---

## 2. Provision Cloudflare D1 & Worker (`relay/`)

```powershell
cd "D:\Sushi V2\relay"
npm install
npx wrangler login
npx wrangler d1 create sushi-relay-db
```

Copy the returned `database_id` into `relay/wrangler.toml` under `[[d1_databases]]` (non-secret identifier only).

Apply the schema (`offline_queue` + `edge_rate_limits`):

```powershell
npx wrangler d1 execute sushi-relay-db --remote --file=schema.sql
```

Update `TAILSCALE_ORIGIN` in `relay/wrangler.toml` with your persistent Tailscale DNS name (from `tailscale status --json`, e.g., `https://elitebook.<tailnet>.ts.net`).

---

## 3. Set Worker Secrets (NEVER in `wrangler.toml`)

Generate a strong `SUSHI_RELAY_SECRET` (distinct from `SUSHI_APP_SECRET`):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Upload all 4 secrets via `wrangler secret put`:

```powershell
cd "D:\Sushi V2\relay"
npx wrangler secret put SUSHI_APP_SECRET
npx wrangler secret put SUSHI_RELAY_SECRET
npx wrangler secret put GEMINI_API_KEY
npx wrangler secret put GROQ_API_KEY
```

Deploy the Worker:

```powershell
npx wrangler deploy
```

Note the deployed URL: `https://sushi-relay.<your-subdomain>.workers.dev`.

---

## 4. Configure Local Laptop (`.env`) & Tailscale Funnel

In `"D:\Sushi V2\.env"`:

```dotenv
SUSHI_MODE=hybrid
SUSHI_APP_SECRET=<same-secret-as-worker>
SUSHI_RELAY_URL=https://sushi-relay.<your-subdomain>.workers.dev
SUSHI_RELAY_SECRET=<same-relay-secret-as-worker>
TAILSCALE_HOSTNAME=elitebook.<your-tailnet>.ts.net
```

Start the local Sushi server and Tailscale Funnel in two terminals:

```powershell
# Terminal 1 (Windows Interactive Session 1)
cd "D:\Sushi V2"
uv run sushi start

# Terminal 2
cd "D:\Sushi V2"
uv run python scripts/start_tunnel.py --mode hybrid --port 8090
```

Scan the printed QR code with your phone to open and install the Sushi PWA at your permanent `*.workers.dev` URL.

---

## 5. Verification Checklist

1. **Awake:** `curl https://sushi-relay.<your-subdomain>.workers.dev/api/health` returns `{"status":"ok","relay":true,"laptop_online":true,"queued_count":0}`.
2. **Direct Funnel Rejection:** Hitting `https://<TAILSCALE_HOSTNAME>/api/auth/login` directly without `X-Sushi-Origin-Signature` returns `401`.
3. **Asleep:** Put laptop to sleep → PWA header transitions to `Laptop Sleeping (Queued)`, `POST /api/chat` streams Gemini/Groq SSE replies, and `GET /api/health` increments `queued_count`.
4. **Wake-Drain Sync:** Wake laptop → within `30s`, `WakeDrainWorker` drains queued items in strict `id ASC` order into `data/sushi.db` and `queued_count` returns to `0`.
