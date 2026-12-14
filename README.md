<p align="left">
  <img src="server/icon.svg" alt="Paseo Usage icon" width="48" height="48">
</p>

# paseo-usage-dashboard

[한국어](README.ko.md)

A lightweight, zero-dependency web dashboard (PWA) for viewing AI quota usage already collected by [Paseo](https://paseo.sh) — without opening Paseo or exposing credentials.

<p align="center">
  <img src="docs/screenshot-en.png" alt="Paseo Usage dashboard screenshot (English)" width="420">
</p>

## Highlights

- **Zero external dependencies**: Python 3 standard library + a single static HTML file.
- **Anonymized by design**: Strips account emails, account IDs, and credentials. Only provider names, icons, plan labels, remaining percentages, reset times, tones, balances, and details are published.
- **Two deployment modes**:
  - **Same-host (single machine)**: Collector writes `usage.json` directly to disk; serve `server/` with `server.py` (read-only) or any static web server.
  - **Split-host (remote push)**: Collector runs on your Paseo machine and pushes sanitized JSON via Bearer-authenticated `POST /push` to an always-on server (e.g., Raspberry Pi or VPS).
- **Cross-platform collector**: Works on macOS, Linux, and Windows (anywhere `paseo usage ls --json` and Python 3 run).
- **Smart polling**: Run every 60 seconds without hammering provider APIs — Paseo caches fetches for 5 minutes internally, and the collector skips pushing when the snapshot hasn't changed (with a 5-minute heartbeat).
- **Clean mobile UI**: Dark theme, provider icons, remaining-percentage bars colored by Paseo's `tone`, automatic `ko`/`en` locale detection, auto-refresh every 60s and on tab focus, and per-browser card reordering (`localStorage`).

## Repository Layout

```text
collector/
  collect.py              # Runs `paseo usage ls --json`, sanitizes, writes locally or POSTs
  config.json.example     # Sample config for remote push mode
server/
  server.py               # Static server + optional Bearer-authenticated POST /push
  index.html              # Single-file responsive dashboard (ko/en locale aware)
  manifest.webmanifest    # PWA manifest ("Add to Home Screen")
examples/
  launchd.plist.example          # macOS 1-minute scheduler
  systemd-collector.service      # Linux collector unit
  systemd-collector.timer        # Linux 1-minute timer
  systemd-server.service         # Server systemd unit
  Caddyfile.example              # Reverse proxy with automatic HTTPS
```

## Quick Start

### Option A: Same-host (single machine)

1. Write the sanitized snapshot next to `server/index.html` (or any directory):

   ```bash
   python3 collector/collect.py --output /var/lib/paseo-usage/usage.json
   ```

2. Serve it read-only (`POST /push` is disabled when `PASEO_USAGE_TOKEN` is unset):

   ```bash
   DATA_FILE=/var/lib/paseo-usage/usage.json PORT=9475 python3 server/server.py
   ```

   Or point any static server (Caddy, nginx) directly at a directory containing `index.html`, `manifest.webmanifest`, and `usage.json`.

3. Schedule `collector/collect.py` every 60 seconds using `launchd` (macOS), `systemd` timer / `cron` (Linux), or Task Scheduler (Windows).

### Option B: Split-host (Paseo machine → always-on server)

1. **On the server**:
   - Copy `server/server.py`, `server/index.html`, and `server/manifest.webmanifest` to `/opt/paseo-usage/`.
   - Generate a bearer token and save it as `PASEO_USAGE_TOKEN=<token>` in `/etc/paseo-usage.env` (`chmod 600`).
   - Install `examples/systemd-server.service` and enable it (`systemctl enable --now paseo-usage`).
   - Put it behind a reverse proxy with HTTPS (see `examples/Caddyfile.example`).

2. **On the Paseo machine**:
   - Create `~/.config/paseo-usage/config.json` (`chmod 600`) from `collector/config.json.example`:

     ```json
     {
       "url": "https://paseo-usage.example.com/push",
       "token": "your-long-random-secret"
     }
     ```

   - Test once:

     ```bash
     python3 collector/collect.py
     ```

   - Schedule it every 60 seconds (see `examples/launchd.plist.example` or `examples/systemd-collector.*`).

## Activity Mode

The header toggle `Paseo | Activity` (remembered per browser) switches from the default view to an aggregate activity view: each card shows how many local Paseo **background (BG)** agents are currently running on that provider (`BG n`), and each quota window shows the percentage-point change over the last 15 minutes.

- BG counts come from read-only `paseo ls --global --background --json` and `paseo workspace ls --background --json` against the local daemon, sampled at most every `activitySampleSeconds` (default 60). An agent counts when its status is `running`, its provider exactly matches the pool's, and either its own `background` flag or its workspace's `background` flag is true. Foreground agents are ignored (`backgroundWork` is not used). If a running agent can't be classified, the listing fails, or a provider has several pools, the count is unavailable instead of guessed. It stops being shown as live once the sample is about 3 minutes old.
- The 15-minute delta reuses the usage the collector already reads (no extra provider calls, no `--refresh`). Observations stay local in `~/.config/paseo-usage/activity_samples.json` (mode 600, up to 120 observations per window, opaque keys). The stripe shows usage since exactly 15 minutes before the latest observation. Hover, focus or tap the bar for the value. Only interpolation between observations at most 10 minutes apart adds `estimated: true`. The stripe stays hidden for unavailable providers, observations older than 10 minutes, missing baselines, resets, decreasing usage or zero change.
- Only derived values are published: `accounts[].activity = {running, windows: [{id, delta15m, status, estimated?}]}` and a top-level `activity = {version, sampledAt (minute), deltaMinutes}`. No agent names, IDs, projects, workspaces or raw history. Older snapshots without these fields still render.
- Disable with `"activity": false` in `config.json`; the next collector run republishes without activity fields. While enabled, the minute-level `sampledAt` changes each run, so the snapshot is rewritten about every minute (no extra provider calls).

## Environment Variables (`server/server.py`)

| Variable | Default | Description |
|---|---|---|
| `HOST` | `127.0.0.1` | Bind address |
| `PORT` | `9475` | Bind port |
| `PASEO_USAGE_TOKEN` | *(unset)* | Enables `POST /push` with `Authorization: Bearer <token>` when set; read-only when unset |
| `STATE_DIRECTORY` | `/var/lib/paseo-usage` | Directory for `usage.json` |
| `DATA_FILE` | `$STATE_DIRECTORY/usage.json` | Explicit path to `usage.json` |

## License

MIT
