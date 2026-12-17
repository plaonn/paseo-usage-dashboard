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
- **Last-known fallback on fetch failure**: The collector caches each pool's last anonymized snapshot locally (`~/.config/paseo-usage/last_known.json`, mode `0600`, keyed by hashed pool ID, 7-day TTL). When a fetch fails (e.g., `expired`), the dashboard keeps the error notice and live `FG/BG` chip clear while showing the paused last-known bars, pace forecasts, and learned Activity overlays muted and desaturated, marking expired reset windows as passed and omitting live active-slot consumption traces.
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

The header toggle `Paseo | Activity` (remembered per browser) switches from the default view to an aggregate activity view: each card shows how many local Paseo **foreground (FG)** and **background (BG)** agents are currently running on that provider (`FG f · BG b`), each started 5-hour window shows how much of its time has elapsed, and a weekly bar can show a ruler spaced by one full 5-hour window's worth of weekly usage.

- FG/BG counts come from read-only `paseo ls --global --background --json` and `paseo workspace ls --background --json` against the local daemon, sampled at most every `activitySampleSeconds` (default 60). An agent counts when its status is `running` and its provider exactly matches the pool's: it is classified as BG when either its own `background` flag or its workspace's `background` flag is true, and as FG when both are explicitly false (`backgroundWork` is not used). Clicking or tapping the `FG f · BG b` chip opens a compact popup grouped by `(model, thinking)` with FG/BG counts (or a brief status line when 0 agents are running or counts are unavailable). If a running agent can't be classified, the listing fails, or a provider has several pools, the counts and breakdown are unavailable instead of guessed. They stop being shown as live once the sample is about 3 minutes old.
- **5h elapsed benchmark**: a marker on each 5-hour bar (`durationSeconds` 18000 with a future `resetsAt` at most 5 hours away) showing elapsed time ÷ 5 hours next to actual use (not a forecast). Windows without a reset, a reset that has already passed, unavailable providers and observations older than 10 minutes get no marker (no new window is assumed).
- **Weekly ruler**: shown only when the ratio "weekly pp per full 5h" is measured, never assumed (no fixed 10:1). The collector keeps, locally, the first and last paired observation of each (plan, 5h reset, weekly reset) segment for pools with exactly one 5-hour and one weekly window, as well as explicitly verified provider+window ID pairs (currently Antigravity's `gemini-5h`/`gemini-weekly` and `3p-5h`/`3p-weekly`, tracked independently; display order follows [docs/usage-window-display.md](docs/usage-window-display.md)). Unmapped or unknown multi-window shapes are suppressed. Segments with a usage decrease, saturation at 100%, plan change or a different reset are not stitched. Integer reports count as ±0.5pp; even a single informative paired comparison with a strictly positive lower bound (and consistent segments) can publish a **preliminary** best-effort ruler (dashed marks and `≈`), which switches to a **precise** solid ruler once at least 50pp of 5-hour movement is measured with rounding bounds within ±12.5%. Zero-denominator, zero weekly movement, and inconsistent segments remain withheld.
- **Usable 5h balance** — When the weekly quota limits the remaining 5h balance, the bright segment ends at the current balance and shrinks from the right as you use it. The dimmed portion on the left is constrained by the weekly quota. For example, 4% weekly remaining at 10 weekly percentage points per full 5h window gives ≈40% usable. If the weekly reset comes first, the estimate applies until then. Details show the range for preliminary estimates.
- **Idle and anomalous windows**: At 100% remaining, a missing 5h reset does not hide a measured weekly ruler or start an active slot. If usage drops unexpectedly, the collector saves the first rejected reading locally. Accepted observations before the drop can support a preliminary ruler only when clean history alone is insufficient and the measurements agree.
- **Weekly allowance** — A solid outline and bright fill show one estimated 5h allowance. Without a reliable opening, the outline ends at the weekly balance and no allowance is deducted from the count. Only a valid 5h clock adds an elapsed marker.
- **Current 5h slot footprint & per-bar details**: closed Activity rows stay visually clean (primary label, remaining %, bar marks, and `≈` when preliminary). Clicking or tapping a row opens only the hidden details for that bar (closed by default): a 5-hour row shows its elapsed percentage and, when capped by the weekly quota, the weekly-cap note (with reset-order / preliminary range when applicable); a weekly row shows the measured weekly ratio with lower–upper bounds and, when the current 5-hour opening is tight, this 5-hour window's weekly usage (or a single withheld-status line when no ruler is drawn). Values already visible on the card or row are not repeated, and no time-to-exhaustion is claimed.
- Observations stay local in `~/.config/paseo-usage/activity_samples.json` (mode 600, opaque keys, segment endpoints only, at most 80 segments or 14 days per pool). Version-1 15-minute series are dropped.
- Only derived values are published: `accounts[].activity = {running, runningFg, runningDetails, ruler}` (or `{running, runningFg, runningDetails, rulers: [...]}` for verified multi-pair pools, where `running` is the BG count, `runningFg` is the FG count, and `runningDetails` is an aggregated list of `{kind: "fg"|"bg", count, model?, thinking?}`) where each ruler is `{status}` (plus `{fiveHourId, weeklyId}` in multi-pair lists) or `{status: "ok", confidence: "preliminary"|"precise", fiveHourId, weeklyId, slotPct, slotLow, slotHigh, slot?: {openedPct, openedLow, openedHigh, basis}}`, and a top-level `activity = {version: 2, sampledAt (minute)}`. No agent names, IDs, projects, workspaces or raw history. Older snapshots without these fields still render.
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
