# Project Sushi — `SUSHI_MODE=split` (Cloud Linux Brain <-> Windows Body)

Deploy Sushi's always-on Cloud Brain on an Oracle Always Free (`1 GB` ARM/AMD) or Azure Student Linux VM paired with your Windows Interactive Session 1 Body over **Tailscale Personal (`$0`)** — zero Docker, zero public ports, `<= 384 MB` steady RSS (`500 MB` `MemoryMax`).

## 1. Cloud Brain Setup (`systemd`)

1. Install Python `>=3.12` and `uv`, clone into `/opt/sushi`, and run `uv sync --no-dev`.
2. Configure `/opt/sushi/.env` (`chmod 600`):
   ```dotenv
   SUSHI_MODE=split
   SUSHI_APP_SECRET=<strong-random-secret>
   SUSHI_SPLIT_SECRET=<shared-hmac-secret-matching-windows-body>
   SUSHI_SPLIT_BODY_URL=https://<win-body>.<tailnet>.ts.net
   SUSHI_SPLIT_SQLITE_RETENTION_DAYS=30
   ```
3. Install `deploy/split/sushi-brain.service` and start:
   ```bash
   sudo cp /opt/sushi/deploy/split/sushi-brain.service /etc/systemd/system/sushi-brain.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now sushi-brain.service
   ```

## 2. Reverse Proxy & Tailscale Serve (`deploy/split/Caddyfile`)

- Recommended zero-config tailnet HTTPS:
  `sudo tailscale serve --bg http://127.0.0.1:8090`
- Or terminate TLS with Caddy using `deploy/split/Caddyfile`.

## 3. Optional Pruned `npx n8n` (`deploy/split/n8n-pruned.env.example`)

- Copy `deploy/split/n8n-pruned.env.example` to `/opt/sushi/.n8n.env` (`chmod 600`) to trigger `http://127.0.0.1:8090/api/webhooks/local-trigger` with `SUSHI_LOCAL_TRIGGER_SECRET`.

## 4. Offline Fallback & Retention

- **Body Asleep:** Brain rejects `SafetyTier.RED` desktop commands immediately and queues `<= 50` idempotent `GREEN`/`YELLOW` actions in `split_outbox` (`24h` TTL).
- **Brain Unreachable:** Windows Body automatically falls back to `SUSHI_MODE=local` without stalling local fast-path or voice workflows.
- **SQLite Retention:** `MemoryStore.prune_old_records(retention_days=30)` prunes episodic records beyond `SUSHI_SPLIT_SQLITE_RETENTION_DAYS` and runs `PRAGMA wal_checkpoint(TRUNCATE)`.
