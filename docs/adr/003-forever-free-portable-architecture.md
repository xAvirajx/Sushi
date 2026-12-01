# ADR 003: Forever-Free, Open-Source Portable Architecture (`local` / `hybrid` / `split`)

- **Status:** Accepted
- **Date:** 2026-12-01
- **Context:** The developer codes from both a low-RAM Windows 11 laptop (HP EliteBook 840 G2, ~800 MB free RAM) and a temporary 1-year Azure student VM (`azure-eastasia`, 1 GiB RAM) from phone. Depending on Azure, Docker Desktop, ChromaDB, or local LLMs (Ollama/OmniParser) would either break after 1 year or exhaust RAM.
- **Decision:**
  1. **Strict Dev vs. Runtime Separation:** `azure-eastasia` is solely a Git-synced dev workbench (`~/projects/Sushi`). `Sushi` has zero runtime dependency on Azure or expiring cloud trials.
  2. **Three Portable Modes (`SUSHI_MODE`):**
     - `local` **(Default):** All-local Python `>=3.12` + Hermes + Local Body (`<= 384 MB` target, `500 MB` hard watchdog cap) + `cloudflared` tunnel.
     - `hybrid` **(Optional 24/7 Free):** Adds Cloudflare Worker (`workers/whatsapp-relay/`, 100k req/day forever-free, no credit card) for 24/7 WhatsApp availability while the laptop sleeps.
     - `split` **(Optional Power User):** Provider-agnostic Linux `systemd` bundle (`deploy/byo-linux/`) for BYO always-free hosts (Oracle Always Free, Raspberry Pi, spare Termux Android + Tailscale).
  3. **Lean Storage & Cloud Vision:** Replace ChromaDB with SQLite + FTS5 + Markdown (`<= 25 MB` RAM). Use Cloud Gemini Vision (`gemini-3.8-flash`) for Tier 3 only—never local OmniParser or Ollama.
- **Consequences:**
  - ₹0/month permanent operating cost with no expiring student credit cliff.
  - Fits comfortably on 800 MB free RAM laptops without Docker Desktop.
  - Clean GitHub `main` workflow seamlessly bridges Windows (`"D:\Sushi V2"`) and Linux (`~/projects/Sushi`).
