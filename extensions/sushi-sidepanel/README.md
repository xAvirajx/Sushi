# Sushi Side-Panel (Chrome & Microsoft Edge MV3 Extension)

Zero-build Manifest V3 companion side-panel for Project Sushi (`http://127.0.0.1:8090`).

## Security Model
- **Minimal Permissions:** Requests only `sidePanel`, `activeTab`, `scripting`, and `storage`. Zero `<all_urls>`, zero `cookies`, zero `history`, zero silent background `content_scripts`.
- **Loopback-Only & Pinned Origin:** `manifest.json` CSP locks `connect-src` exclusively to local loopback `http://127.0.0.1:8090` / `ws://127.0.0.1:8090` (`http://localhost:8090` / `ws://localhost:8090`). The side-panel talks directly to the local Sushi server, NOT the remote Cloudflare Worker Relay (`SUSHI_RELAY_URL`). Out of the box, the manifest-pinned ID (`gnpgmfhdlkepjppdkkjiieabkoibnhdb`) is pre-allowed for Chrome and Edge even when `SUSHI_EXTENSION_ID` is unset.
- **Zero-Cookie Local Storage Auth:** Stores `SUSHI_APP_SECRET` in `chrome.storage.local` via a one-time 6-digit Windows Tray pairing code (`POST /api/presence/pair/claim`), never in cookies or visited-tab DOM.
- **Anti-ThisBash Red Isolation:** SafetyTier `RED` `[Approve]` is strictly disabled in the browser extension (`403 RED_APPROVAL_BROWSER_FORBIDDEN`); only `[Deny]` is available in the side-panel, while approvals require hardware confirmation on the native Windows 11 modal or authenticated PWA.

## Sideloading in Google Chrome
1. Open `chrome://extensions` in Chrome.
2. Enable **Developer mode** (top-right).
3. Click **Load unpacked** and select `"D:\Sushi V2\extensions\sushi-sidepanel"`.
4. Copy the pinned Extension ID (`gnpgmfhdlkepjppdkkjiieabkoibnhdb` from `manifest.json` `"key"`) and set `SUSHI_EXTENSION_ID=gnpgmfhdlkepjppdkkjiieabkoibnhdb` (or `SUSHI_EXTENSION_ORIGINS=chrome-extension://gnpgmfhdlkepjppdkkjiieabkoibnhdb`) in `.env`.
5. Click the Sushi icon in Chrome's toolbar to open the Side-Panel.

## Sideloading in Microsoft Edge
1. Open `edge://extensions` in Microsoft Edge.
2. Enable **Developer mode** (bottom-left).
3. Click **Load unpacked** and select `"D:\Sushi V2\extensions\sushi-sidepanel"`.
4. Copy the Extension ID (`gnpgmfhdlkepjppdkkjiieabkoibnhdb` or Edge-assigned ID) into `SUSHI_EXTENSION_ID` / `SUSHI_EXTENSION_ORIGINS` in `.env`.
5. Click the Sushi toolbar icon to open the global Side-Panel (`side_panel.default_path` keeps it persistent across tab switches, avoiding Edge #142 vanishing-panel bugs).

## Pairing
1. Start Sushi (`uv run sushi start --with-tray`).
2. Right-click the Windows System Tray icon and choose **Show 6-Digit Pairing Code** (or run `uv run sushi pair`).
3. Enter the 6-digit code in the Side-Panel and click **Connect Locally**.
