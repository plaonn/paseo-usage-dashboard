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
DEFAULT_ORDER = {"claude": 0, "codex": 1, "antigravity": 2}
HEARTBEAT_SEC = 300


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

    accounts = sanitize(json.loads(p.stdout))
    digest = hashlib.sha256(json.dumps(accounts, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    now = time.time()
    state_path = os.path.expanduser(cfg.get("stateFile") or DEFAULT_STATE)
    heartbeat = int(cfg.get("heartbeatSeconds", HEARTBEAT_SEC))
    prev = load_json(state_path)
    if not args.force and prev.get("hash") == digest and (now - prev.get("pushedAt", 0)) < heartbeat:
        return

    doc = {"generatedAt": datetime.now(timezone.utc).isoformat(), "accounts": accounts}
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
