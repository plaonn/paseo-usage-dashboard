#!/usr/bin/env python3
"""Collect `paseo usage ls --json`, strip identity, and write locally or POST remotely."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone

CFG_DIR = os.path.expanduser("~/.config/paseo-usage")
DEFAULT_CFG = os.path.join(CFG_DIR, "config.json")
DEFAULT_STATE = os.path.join(CFG_DIR, "last_push.json")
DEFAULT_ACTIVITY_STATE = os.path.join(CFG_DIR, "activity_samples.json")
DEFAULT_ORDER = {"claude": 0, "codex": 1, "antigravity": 2}
HEARTBEAT_SEC = 300

# Activity mode (aggregate only). Samples stay local; only derived numbers are published.
ACTIVITY_VERSION = 1
ACTIVITY_SAMPLE_SEC = 60          # local `paseo ls` cadence, independent of usage heartbeat
DELTA_WINDOW_SEC = 15 * 60        # comparison span
MAX_BRACKET_SEC = 10 * 60
FRESH_SEC = 10 * 60               # quota delta: latest observation (5-min provider cache) must be this recent
RUNNING_FRESH_SEC = 180           # BG count: ~60s cadence, so >~3 missed polls is no longer live
FUTURE_SKEW_SEC = 60              # timestamps further in the future are rejected
RESET_TOLERANCE_SEC = 120         # resetsAt jitter still counts as the same accounting window
MAX_SAMPLES = 120                 # per pool/window, observations (~2h at one per minute)
MAX_SAMPLE_AGE_SEC = 3 * 3600


def find_paseo(cfg):
    if cfg.get("paseoBin"):
        return os.path.expanduser(cfg["paseoBin"])
    found = shutil.which("paseo")
    if found:
        return found
    for candidate in ("~/.local/bin/paseo", "/usr/local/bin/paseo", "/opt/homebrew/bin/paseo"):
        p = os.path.expanduser(candidate)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return "paseo"


def sanitize_icon(svg):
    if isinstance(svg, str):
        s = svg.strip()
        if s.startswith("<svg") and len(s) <= 8192 and "<script" not in s.lower():
            return s
    return None


def sanitize(raw):
    counts, out = {}, []
    ordered = sorted(
        raw,
        key=lambda x: (DEFAULT_ORDER.get(x.get("sourceId") or "", 99), x.get("id", "")),
    )
    for a in ordered:
        src_id = a.get("sourceId") or "unknown"
        src = a.get("sourceLabel") or src_id
        rep = a.get("report") or {}
        if a.get("defaultEnabled") is False and rep.get("status") != "available":
            continue
        counts[src_id] = counts.get(src_id, 0) + 1
        out.append({
            "key": src_id if counts[src_id] == 1 else f"{src_id}#{counts[src_id]}",
            "source": src_id,
            "name": src,
            "_n": counts[src_id],
            "icon": sanitize_icon(a.get("icon")),
            "plan": rep.get("planLabel"),
            "status": rep.get("status"),
            "problem": (rep.get("problem") or {}).get("kind"),
            "fetchedAt": a.get("fetchedAt"),
            "successfulAt": a.get("successfulAt"),
            "observedAt": rep.get("observedAt"),
            "windows": [
                {
                    k: w.get(k)
                    for k in (
                        "id",
                        "label",
                        "usedPct",
                        "remainingPct",
                        "resetsAt",
                        "durationSeconds",
                        "runsOutAt",
                        "tone",
                    )
                }
                for w in rep.get("windows") or []
            ],
            "balances": [
                {k: b.get(k) for k in ("label", "remaining", "unit", "tone")}
                for b in rep.get("balances") or []
            ],
            "details": [
                {k: d.get(k) for k in ("label", "value", "tone")}
                for d in rep.get("details") or []
            ],
        })
    totals = {}
    for a in out:
        totals[a["source"]] = totals.get(a["source"], 0) + 1
    for a in out:
        if totals[a["source"]] > 1:
            a["name"] = f'{a["name"]} #{a["_n"]}'
        del a["_n"]
    return out


def parse_iso(v):
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def minute_iso(ts):
    return datetime.fromtimestamp(int(ts // 60) * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:00Z")


def pool_ref(raw_id):
    """Opaque local-only key; raw account IDs are never stored or published."""
    return hashlib.sha256(("paseo-usage-pool:" + str(raw_id)).encode()).hexdigest()[:16]


def classify_background(agent, workspace_bg):
    """True = BG, False = FG, None = unknown.

    Paseo's native JSON has two separate signals: the agent-level `background`
    flag and the workspace-level `background` flag from `workspace ls`. An agent
    is BG if either is true. It is FG only when the agent flag is an explicit
    false *and* its workspace is listed with an explicit false. `backgroundWork`
    is unrelated (agent work state) and is deliberately ignored.
    """
    flag = agent.get("background")
    if flag is True:
        return True
    if flag is not False:
        return None
    ws = agent.get("workspaceId")
    if not isinstance(ws, str) or ws not in workspace_bg:
        return None
    return workspace_bg[ws]


def count_running(snapshot, raw_accounts, sanitized):
    """Count running BG agents per pool by exact provider == sourceId.

    Returns {sanitized_key: int|None}. None means unavailable: listing failed, the
    provider has several pools (mapping would be a guess), or a running agent of that
    provider cannot be classified BG/FG. 0 is a real zero. Running FG agents are ignored.
    """
    per_source = {}
    for a in sanitized:
        per_source[a["source"]] = per_source.get(a["source"], 0) + 1
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("agents"), list) \
            or not isinstance(snapshot.get("workspaces"), list):
        return {a["key"]: None for a in sanitized}
    workspace_bg = {}
    for w in snapshot["workspaces"]:
        if isinstance(w, dict) and isinstance(w.get("workspaceId"), str) and isinstance(w.get("background"), bool):
            workspace_bg[w["workspaceId"]] = w["background"]
    bg, unknown = {}, set()
    for ag in snapshot["agents"]:
        if not isinstance(ag, dict) or ag.get("status") != "running":
            continue
        prov = str(ag.get("provider") or "").split("/", 1)[0]
        kind = classify_background(ag, workspace_bg)
        if kind is None:
            unknown.add(prov)
        elif kind:
            bg[prov] = bg.get(prov, 0) + 1
    out = {}
    for a in sanitized:
        src = a["source"]
        out[a["key"]] = None if per_source[src] != 1 or src in unknown else bg.get(src, 0)
    return out


def _paseo_json(paseo_bin, args):
    try:
        p = subprocess.run([paseo_bin, *args], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            return None
        data = json.loads(p.stdout)
        return data if isinstance(data, list) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def list_agents(paseo_bin):
    """Read-only local daemon listing of agents and workspaces. None when unavailable."""
    agents = _paseo_json(paseo_bin, ["ls", "--global", "--background", "--json"])
    if agents is None:
        return None
    workspaces = _paseo_json(paseo_bin, ["workspace", "ls", "--background", "--json"])
    if workspaces is None:
        return None
    return {"agents": agents, "workspaces": workspaces}


def observed_usage(w):
    used = w.get("usedPct")
    remaining = w.get("remainingPct")
    if used is None and type(remaining) in (int, float):
        used = 100 - remaining
    return used if type(used) in (int, float) and 0 <= used <= 100 else None


def record_samples(state, raw_accounts, sanitized, now):
    """Keep distinct observations at provider precision, bounded by age and count."""
    if not state.get("preciseTimes"):
        state["pools"] = {}  # legacy minute buckets cannot establish exact baselines
        state["preciseTimes"] = True
    pools = state.setdefault("pools", {})
    refs = {}
    ordered = sorted(
        raw_accounts,
        key=lambda x: (DEFAULT_ORDER.get(x.get("sourceId") or "", 99), x.get("id", "")),
    )
    kept = [a for a in ordered
            if not (a.get("defaultEnabled") is False and (a.get("report") or {}).get("status") != "available")]
    for raw, acct in zip(kept, sanitized):
        ref = pool_ref(raw.get("id") or acct["key"])
        refs[acct["key"]] = ref
        if acct.get("status") != "available":
            continue
        obs = parse_iso(acct.get("observedAt") or acct.get("successfulAt"))
        if obs is None or obs > now + FUTURE_SKEW_SEC:
            continue
        for w in acct.get("windows") or []:
            used = observed_usage(w)
            if used is None or not w.get("id"):
                continue
            series = pools.setdefault(ref, {}).setdefault(str(w["id"]), [])
            if series and series[-1]["t"] >= obs:
                continue
            series.append({"t": obs, "u": used, "r": parse_iso(w.get("resetsAt"))})
    for ref in list(pools):
        for wid in list(pools[ref]):
            s = [x for x in pools[ref][wid] if now - x["t"] <= MAX_SAMPLE_AGE_SEC][-MAX_SAMPLES:]
            if s:
                pools[ref][wid] = s
            else:
                del pools[ref][wid]
        if not pools[ref]:
            del pools[ref]
    return refs


def window_delta(series, now, current=None):
    """Compare the card observation with its exact or bracketed 15-minute baseline."""
    if current is None:
        return None, "unavailable"
    if not series:
        return None, "noBaseline"
    latest = series[-1]
    if latest["t"] != current[0] or latest["u"] != current[2]:
        return None, "stale"
    if latest["r"] is None or current[1] is None or abs(latest["r"] - current[1]) > RESET_TOLERANCE_SEC:
        return None, "reset"
    if not (-FUTURE_SKEW_SEC <= now - latest["t"] <= FRESH_SEC):
        return None, "stale"
    target = latest["t"] - DELTA_WINDOW_SEC
    start = next((i for i in reversed(range(len(series))) if series[i]["t"] <= target), None)
    if start is None:
        return None, "noBaseline"
    if current[1] <= now:
        return None, "reset"
    span = series[start:]
    for sample in span:
        if sample["r"] is None or sample["r"] <= now or abs(sample["r"] - latest["r"]) > RESET_TOLERANCE_SEC:
            return None, "reset"
        if type(sample["u"]) not in (int, float) or not 0 <= sample["u"] <= 100:
            return None, "unavailable"
    if any(a["t"] >= b["t"] or a["u"] > b["u"] for a, b in zip(span, span[1:])):
        return None, "reset"
    left, right = span[:2]
    base = left["u"]
    estimated = left["t"] != target
    if estimated:
        gap = right["t"] - left["t"]
        if gap > MAX_BRACKET_SEC:
            return None, "noBaseline"
        base += (right["u"] - base) * ((target - left["t"]) / gap)
    return round(latest["u"] - base, 6), "estimated" if estimated else "ok"


def build_activity(state, refs, running, sanitized, now, sampled_at):
    """Attach only derived, aggregate fields to each sanitized account."""
    for acct in sanitized:
        series = state.get("pools", {}).get(refs.get(acct["key"]), {})
        obs = parse_iso(acct.get("observedAt") or acct.get("successfulAt"))
        deltas = []
        for w in acct.get("windows") or []:
            cur = None
            if acct.get("status") == "available" and obs is not None and obs <= now + FUTURE_SKEW_SEC:
                cur = (obs, parse_iso(w.get("resetsAt")), observed_usage(w))
            d, st = window_delta(series.get(str(w.get("id"))), now, cur)
            entry = {"id": w.get("id"), "delta15m": d, "status": st}
            if st == "estimated":
                entry.update(status="ok", estimated=True)
            deltas.append(entry)
        acct["activity"] = {
            "running": running.get(acct["key"]),
            "windows": deltas,
        }
    return {"version": ACTIVITY_VERSION, "sampledAt": minute_iso(sampled_at) if sampled_at else None,
            "deltaMinutes": DELTA_WINDOW_SEC // 60}


def collect_activity(cfg, paseo_bin, raw_accounts, sanitized, now, agents_fn=list_agents):
    if cfg.get("activity", True) is False:
        return None
    path = os.path.expanduser(cfg.get("activityStateFile") or DEFAULT_ACTIVITY_STATE)
    state = load_json(path) or {}
    cadence = int(cfg.get("activitySampleSeconds", ACTIVITY_SAMPLE_SEC))
    last = state.get("running") or {}
    if last.get("at") and 0 <= now - last["at"] < cadence:
        running, sampled_at = last.get("counts") or {}, last["at"]
    else:
        agents = agents_fn(paseo_bin)
        running = count_running(agents, raw_accounts, sanitized)
        sampled_at = now if agents is not None else last.get("at")
        if agents is not None:
            state["running"] = {"at": now, "counts": running}
    refs = record_samples(state, raw_accounts, sanitized, now)
    if sampled_at is None or not (-FUTURE_SKEW_SEC <= now - sampled_at <= RUNNING_FRESH_SEC):
        running = {a["key"]: None for a in sanitized}
    meta = build_activity(state, refs, running, sanitized, now, sampled_at)
    try:
        atomic_write(path, json.dumps(state, separators=(",", ":")).encode(), mode=0o600)
    except OSError:
        pass
    return meta


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def atomic_write(path, data_bytes, mode=0o644):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data_bytes)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main():
    ap = argparse.ArgumentParser(description="Collect anonymized Paseo usage snapshot.")
    ap.add_argument("--config", default=DEFAULT_CFG, help="Path to config.json")
    ap.add_argument("--output", help="Write snapshot to a local file instead of pushing via HTTP")
    ap.add_argument("--force", action="store_true", help="Ignore change-detection cache and always write/push")
    args = ap.parse_args()

    cfg = load_json(os.path.expanduser(args.config))
    output_path = os.path.expanduser(args.output or cfg.get("output") or "")
    push_url = cfg.get("url")
    push_token = cfg.get("token")
    if not output_path and not (push_url and push_token):
        sys.exit("Configure either --output / config.output (same-host) or config.url + config.token (remote push).")

    paseo_bin = find_paseo(cfg)
    p = subprocess.run([paseo_bin, "usage", "ls", "--json"], capture_output=True, text=True, timeout=90)
    if p.returncode != 0:
        sys.exit("paseo failed: " + p.stderr[:200])

    raw = json.loads(p.stdout)
    accounts = sanitize(raw)
    activity = collect_activity(cfg, paseo_bin, raw, accounts, time.time())
    # Digest covers top-level activity too: disabling it changes the digest so the next
    # run republishes without activity instead of waiting for the heartbeat, and the
    # minute `sampledAt` keeps the BG running count's freshness current (~60s cadence).
    digest = hashlib.sha256(
        json.dumps({"accounts": accounts, "activity": activity}, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
    now = time.time()
    state_path = os.path.expanduser(cfg.get("stateFile") or DEFAULT_STATE)
    heartbeat = int(cfg.get("heartbeatSeconds", HEARTBEAT_SEC))
    prev = load_json(state_path)
    if not args.force and prev.get("hash") == digest and (now - prev.get("pushedAt", 0)) < heartbeat:
        return

    doc = {"generatedAt": datetime.now(timezone.utc).isoformat(), "accounts": accounts}
    if activity is not None:
        doc["activity"] = activity
    body = json.dumps(doc, separators=(",", ":")).encode()

    if output_path:
        atomic_write(output_path, body, mode=0o644)
        atomic_write(state_path, json.dumps({"hash": digest, "pushedAt": now}).encode(), mode=0o600)
        print("wrote", output_path, len(body), "bytes")
        return

    req = urllib.request.Request(
        push_url, data=body, method="POST",
        headers={"Authorization": "Bearer " + push_token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        atomic_write(state_path, json.dumps({"hash": digest, "pushedAt": now}).encode(), mode=0o600)
        print("pushed", r.status, len(body), "bytes")


if __name__ == "__main__":
    main()
