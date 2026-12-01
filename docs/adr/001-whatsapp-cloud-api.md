# ADR 001: Official Meta WhatsApp Business Cloud API (`hermes whatsapp-cloud`)

- **Status:** Superseded for Phase 1A by [ADR 004: Installable Sushi PWA Mobile App](004-sushi-pwa-mobile-app.md) (`WHATSAPP_CLOUD_*` dormant/optional for Phase 1B+)
- **Date:** 2026-12-01
- **Context:** Project Sushi v1 (`sushi-v1-archive`) used unofficial Baileys self-chat, which suffered from self-chat message loops, brittle QR session drops, and account ban risk. Meanwhile, the newer WhatsApp Agent Platform beta is unavailable on the project's Meta account.
- **Decision:** Use the official **Meta WhatsApp Business Cloud API** (`hermes whatsapp-cloud`) exclusively:
  - In `SUSHI_MODE=local`, Meta delivers webhooks directly over a free `cloudflared` HTTPS tunnel to the local webhook receiver.
  - In `SUSHI_MODE=hybrid`, a forever-free Cloudflare Worker (`workers/whatsapp-relay/`, 100k req/day free) terminates Meta webhooks 24/7, verifies `X-Hub-Signature-256`, replies via free Gemini/Groq APIs when the laptop sleeps, and forwards/queues desktop actions when online.
  - Inbound senders are restricted by a strict `WHATSAPP_ALLOWED_NUMBERS` E.164 allowlist.
  - Red-tier approvals render as official WhatsApp interactive reply buttons (`Approve` / `Deny`).
- **Consequences:**
  - Zero Baileys/Node session bloat and zero unofficial protocol ban risk.
  - Reliable webhook security (`X-Hub-Signature-256` + verify token) and interactive Red-tier approval buttons.
  - Requires a Meta Business App + system user access token in `.env` (free tier service conversations).
