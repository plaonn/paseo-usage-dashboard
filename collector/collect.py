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
DEFAULT_LAST_KNOWN = os.path.join(CFG_DIR, "last_known.json")
DEFAULT_ACTIVITY_STATE = os.path.join(CFG_DIR, "activity_samples.json")
DEFAULT_ORDER = {"claude": 0, "codex": 1, "antigravity": 2}
HEARTBEAT_SEC = 300
LAST_KNOWN_VERSION = 1
LAST_KNOWN_TTL_SEC = 7 * 86400    # keep last successful snapshot for one weekly cycle

# Activity mode (aggregate only). Samples stay local; only derived numbers are published.
ACTIVITY_VERSION = 2
ACTIVITY_SAMPLE_SEC = 60          # local `paseo ls` cadence, independent of usage heartbeat
RUNNING_FRESH_SEC = 180           # FG/BG counts: ~60s cadence, so >~3 missed polls is no longer live
FUTURE_SKEW_SEC = 60              # timestamps further in the future are rejected
RESET_TOLERANCE_SEC = 120         # resetsAt jitter still counts as the same accounting window
FIVE_HOUR_SEC = 5 * 3600
WEEK_SEC = 7 * 86400

# Verified provider+window ID pairs for pools that expose more than one 5h/weekly
# pair on the same account (checked against installed Paseo antigravity-provider
# and `paseo usage ls --json`). Never match by labels, order, or duration alone.
EXPLICIT_WINDOW_PAIRS = {
    "antigravity": (
        ("gemini-5h", "gemini-weekly"),
        ("3p-5h", "3p-weekly"),
    ),
}

# Weekly ruler: weekly percentage points consumed by one full 5h window, measured only
# from paired observations of the same pool whose plan and both reset identities did
# not change. Only segment endpoints are kept locally (no per-minute history).
PAIR_KEEP_SEC = 14 * 86400        # ~two weekly windows of archived segments
MAX_SEGMENTS = 80                 # per pool
MIN_SEGMENT_DF = 10               # 5h pp a segment must move to contribute
MIN_TOTAL_DF = 50                 # total measured 5h pp before any ratio is shown
MAX_REL_SPREAD = 0.25             # (high - low) / ratio after rounding bounds
MAX_OPEN_SPREAD = 0.5             # opening point bounds must be within half a slot
MAX_SEGMENT_VARIANCE_RATIO = 1.5  # max/min segment rate allowed as preliminary empirical band
DROP_TOLERANCE_PP = 0.5           # tolerate sub-0.5pp float jitter/drift without poisoning a segment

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


def _clean_tag(value):
    if not isinstance(value, str):
        return None
    s = " ".join(value.split()).strip()
    if not s or any(ord(ch) < 32 for ch in s):
        return None
    return s[:80]


def count_running(snapshot, raw_accounts, sanitized):
    """Count running BG and FG agents and aggregate model/thinking per pool.

    Returns ({key: int|None}, {key: int|None}, {key: list|None}) for
    (bg, fg, details). None means unavailable: listing failed, the provider has
    several pools (mapping would be a guess), or a running agent of that
    provider cannot be classified BG/FG. 0 / [] is a real zero.
    """
    per_source = {}
    for a in sanitized:
        per_source[a["source"]] = per_source.get(a["source"], 0) + 1
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("agents"), list) \
            or not isinstance(snapshot.get("workspaces"), list):
        na = {a["key"]: None for a in sanitized}
        return na, dict(na), dict(na)
    workspace_bg = {}
    for w in snapshot["workspaces"]:
        if isinstance(w, dict) and isinstance(w.get("workspaceId"), str) and isinstance(w.get("background"), bool):
            workspace_bg[w["workspaceId"]] = w["background"]
    bg, fg, details, unknown = {}, {}, {}, set()
    for ag in snapshot["agents"]:
        if not isinstance(ag, dict) or ag.get("status") != "running":
            continue
        raw_prov = str(ag.get("provider") or "").strip()
        if "/" in raw_prov:
            prov, raw_model = raw_prov.split("/", 1)
        else:
            prov, raw_model = raw_prov, ""
        kind = classify_background(ag, workspace_bg)
        if kind is None:
            unknown.add(prov)
        else:
            if kind:
                bg[prov] = bg.get(prov, 0) + 1
                kind_str = "bg"
            else:
                fg[prov] = fg.get(prov, 0) + 1
                kind_str = "fg"
            model = _clean_tag(raw_model)
            thinking = _clean_tag(ag.get("thinking"))
            bucket = details.setdefault(prov, {})
            dkey = (kind_str, model or "", thinking or "")
            bucket[dkey] = bucket.get(dkey, 0) + 1
    bg_out, fg_out, det_out = {}, {}, {}
    for a in sanitized:
        src = a["source"]
        unavailable = per_source[src] != 1 or src in unknown
        if unavailable:
            bg_out[a["key"]] = None
            fg_out[a["key"]] = None
            det_out[a["key"]] = None
            continue
        bg_out[a["key"]] = bg.get(src, 0)
        fg_out[a["key"]] = fg.get(src, 0)
        items = []
        for (kind_str, model, thinking), count in sorted(
            (details.get(src) or {}).items(),
            key=lambda kv: (0 if kv[0][0] == "fg" else 1, -kv[1], kv[0][1], kv[0][2]),
        ):
            item = {"kind": kind_str, "count": count}
            if model:
                item["model"] = model
            if thinking:
                item["thinking"] = thinking
            items.append(item)
        det_out[a["key"]] = items
    return bg_out, fg_out, det_out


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


def quantum(v):
    """Half of the reporting step: integer reports may hide up to 0.5pp."""
    v = float(v)
    if v.is_integer():
        return 0.5
    text = repr(v)
    decimals = len(text.split(".", 1)[1]) if "." in text and "e" not in text else 6
    return 0.5 * 10 ** -min(decimals, 6)


def resolve_window_pairs(acct):
    """Return ([(five, week), ...], status) for an account.

    Single-pair pools keep exact 1x5h + 1xweekly matching. Multi-pair pools are
    resolved only through EXPLICIT_WINDOW_PAIRS keyed by (source, five_id, weekly_id);
    duplicate IDs, wrong durations, or unmapped 5h/weekly windows fail closed.
    """
    windows = acct.get("windows") or []
    five = [w for w in windows if w.get("durationSeconds") == FIVE_HOUR_SEC]
    week = [w for w in windows if w.get("durationSeconds") == WEEK_SEC]
    explicit = EXPLICIT_WINDOW_PAIRS.get(acct.get("source"))
    if explicit is not None:
        known_five = {f_id for f_id, _ in explicit}
        known_week = {w_id for _, w_id in explicit}
        by_five, by_week = {}, {}
        for w in five:
            wid = w.get("id")
            if not wid or wid not in known_five or wid in by_five:
                return [], "ambiguous"
            by_five[wid] = w
        for w in week:
            wid = w.get("id")
            if not wid or wid not in known_week or wid in by_week:
                return [], "ambiguous"
            by_week[wid] = w
        pairs = [(by_five[f_id], by_week[w_id]) for f_id, w_id in explicit if f_id in by_five and w_id in by_week]
        return (pairs, "ok") if pairs else ([], "unpaired")
    five_id = [w for w in five if w.get("id")]
    week_id = [w for w in week if w.get("id")]
    if len(five) == 1 and len(week) == 1 and len(five_id) == 1 and len(week_id) == 1:
        return [(five_id[0], week_id[0])], "ok"
    return [], ("ambiguous" if len(five) > 1 or len(week) > 1 else "unpaired")


def pair_storage_key(ref, acct, five_id, weekly_id):
    if acct.get("source") in EXPLICIT_WINDOW_PAIRS:
        return f"{ref}:{five_id}:{weekly_id}"
    return ref


def card_observation(acct, now):
    obs = parse_iso(acct.get("observedAt") or acct.get("successfulAt"))
    return obs if obs is not None and obs <= now + FUTURE_SKEW_SEC else None


def paired_point_for(acct, five, week, now, *, allow_idle=False, allow_cached=False):
    """(obs, five, weekly, fu, wu, fr, wr) for one verified live (or cached) pair, else None."""
    if acct.get("status") != "available" and not (allow_cached and acct.get("cached") is True):
        return None
    obs = card_observation(acct, now)
    if obs is None:
        return None
    fu, wu = observed_usage(five), observed_usage(week)
    fr, wr = parse_iso(five.get("resetsAt")), parse_iso(week.get("resetsAt"))
    if None in (fu, wu, wr):
        return None
    # An idle provider may omit the short clock. Only display history in
    # that case. Never record a point or synthesize a reset.
    idle = allow_idle and fu == 0 and five.get("resetsAt") is None
    if not idle and (fr is None or not (obs < fr <= obs + FIVE_HOUR_SEC + RESET_TOLERANCE_SEC)):
        return None
    if not (obs < wr <= obs + WEEK_SEC + RESET_TOLERANCE_SEC):
        return None
    return obs, five, week, fu, wu, fr, wr


def same_identity(seg, plan, fr, wr):
    return (seg.get("p") == plan and abs(seg["fr"] - fr) <= RESET_TOLERANCE_SEC
            and abs(seg["wr"] - wr) <= RESET_TOLERANCE_SEC)


def is_idle_segment(seg):
    return (not seg.get("bad") and not seg.get("closed")
            and seg["a"][1] == 0 and seg["b"][1] == 0 and seg["a"][2] == seg["b"][2])


def record_pairs(state, refs, sanitized, now):
    """Extend the current (plan, 5h reset, weekly reset) segment of each verified pair."""
    state.pop("pools", None)          # v1 per-window 15-minute series are no longer used
    state.pop("preciseTimes", None)   # (also after a rollback to v1 and upgrade again)
    state["v"] = ACTIVITY_VERSION
    pairs = state.setdefault("pairs", {})
    for acct in sanitized:
        ref = refs.get(acct["key"])
        if ref is None:
            continue
        resolved, _ = resolve_window_pairs(acct)
        for five, week in resolved:
            point = paired_point_for(acct, five, week, now)
            if point is None:
                continue
            obs, five, week, fu, wu, fr, wr = point
            ids = [str(five["id"]), str(week["id"])]
            key = pair_storage_key(ref, acct, ids[0], ids[1])
            arch = pairs.get(key)
            if not arch or arch.get("ids") != ids:
                arch = pairs[key] = {"ids": ids, "segs": []}
            segs = arch["segs"]
            seg = segs[-1] if segs else None
            plan = acct.get("plan")
            if seg is None or not same_identity(seg, plan, fr, wr):
                # Idle 5h=0% windows slide resetsAt forward every poll; update the idle anchor
                # in place instead of spamming empty segments that evict real history.
                if (seg is not None and is_idle_segment(seg) and seg.get("p") == plan
                        and abs(seg["wr"] - wr) <= RESET_TOLERANCE_SEC
                        and fu == 0 and wu == seg["b"][2]):
                    seg["fr"] = fr
                    if obs > seg["b"][0]:
                        seg["b"] = [obs, fu, wu]
                    continue
                if fu < 100 and wu < 100:
                    segs.append({"p": plan, "fr": fr, "wr": wr, "a": [obs, fu, wu], "b": [obs, fu, wu]})
                continue
            last = seg["b"]
            if seg.get("bad") or seg.get("closed") or obs <= last[0]:
                continue
            tol_f = max(2 * quantum(fu), DROP_TOLERANCE_PP)
            tol_w = max(2 * quantum(wu), DROP_TOLERANCE_PP)
            peak_w = seg.get("wh", last[2])
            if fu < last[1] - tol_f or wu < seg["a"][2] - tol_w:
                # Freeze a..b before the rejected observation. Quarantine the
                # rest of this identity and retain the first failure locally.
                seg["bad"] = True
                seg["rejected"] = {"point": [obs, fu, wu], "fr": fr, "wr": wr,
                                   "fiveDrop": fu < last[1] - tol_f,
                                   "weeklyDrop": wu < seg["a"][2] - tol_w}
            elif fu >= 100 or wu >= 100:
                seg["closed"] = True    # saturated: keep the last unsaturated endpoint
            elif fu >= last[1] and wu >= last[2]:
                seg["b"] = [obs, fu, wu]
                if "wh" in seg and wu > seg["wh"]:
                    seg["wh"] = wu
            elif wu < last[2]:
                # Weekly usage corrected downward while 5h did not reset and weekly stayed
                # at/above segment start: track the latest reading and widen weekly uncertainty
                # by the observed peak-to-trough drop instead of poisoning the whole segment.
                new_peak = max(peak_w, last[2])
                seg["wh"] = new_peak
                seg["wd"] = max(seg.get("wd", 0.0), new_peak - wu)
                seg["b"] = [obs, max(last[1], fu), wu]
            elif fu > last[1] or wu > last[2]:
                # Sub-tolerance float jitter on 5h while weekly advances: keep high-water mark.
                seg["b"] = [obs, max(last[1], fu), max(last[2], wu)]
                if "wh" in seg and wu > seg["wh"]:
                    seg["wh"] = wu
    for key in list(pairs):
        segs = [s for s in pairs[key].get("segs", []) if now - s["b"][0] <= PAIR_KEEP_SEC]
        if len(segs) > MAX_SEGMENTS:
            # Drop older idle zero-movement placeholders before evicting informative segments.
            last_seg = segs[-1]
            kept = [s for s in segs[:-1] if not is_idle_segment(s)]
            kept.append(last_seg)
            segs = kept[-MAX_SEGMENTS:]
        if segs:
            pairs[key]["segs"] = segs
        else:
            del pairs[key]


def segment_interval(df, dw, qf, qw):
    return max(0.0, dw - qw) / (df + qf), min(1.0, (dw + qw) / (df - qf))


def _chain_probe_parts(segs, plan):
    """Group consecutive same-week segments with continuous weekly readings into probes.

    When weekly usage did not jump between two consecutive non-bad segments of the same
    (plan, wr), intermediate weekly rounding errors telescope so the probe's weekly
    uncertainty stays quantum(first.a.w) + quantum(last.b.w) instead of growing linearly
    with segment count. Returns (probe_parts, single_seg_intervals).
    """
    chains = []
    raw_checks = []
    for s in segs:
        if s.get("bad") or s.get("p") != plan:
            chains.append(None)  # break continuity across bad or plan-changed segments
            continue
        a, b = s["a"], s["b"]
        df, dw = b[1] - a[1], b[2] - a[2]
        qf, qw = quantum(a[1]) + quantum(b[1]), quantum(a[2]) + quantum(b[2]) + s.get("wd", 0.0)
        informative = df > qf and dw >= -qw and (df >= MIN_SEGMENT_DF or dw > 0)
        if not informative:
            if df == 0 and dw == 0:
                continue  # idle anchor does not break continuity
            chains.append(None)
            continue
        raw_checks.append((df, dw, qf, qw))
        if (chains and chains[-1] is not None
                and not chains[-1][-1].get("closed")
                and abs(chains[-1][-1]["wr"] - s["wr"]) <= RESET_TOLERANCE_SEC
                and abs(a[2] - chains[-1][-1]["b"][2]) <= 1e-6):
            chains[-1].append(s)
        else:
            chains.append([s])

    parts = []
    for chain in chains:
        if not chain:
            continue
        if len(chain) == 1:
            s = chain[0]
            a, b = s["a"], s["b"]
            parts.append((b[1] - a[1], b[2] - a[2],
                          quantum(a[1]) + quantum(b[1]),
                          quantum(a[2]) + quantum(b[2]) + s.get("wd", 0.0)))
        else:
            first, last = chain[0], chain[-1]
            # First segment contributes its observed (b.f - a.f); subsequent chained windows
            # opened from 0% inside the same continuous weekly span, so include a.f -> b.f.
            df = first["b"][1] - first["a"][1]
            qf = quantum(first["a"][1]) + quantum(first["b"][1])
            for s in chain[1:]:
                df += s["b"][1]
                qf += quantum(s["b"][1])
            dw = last["b"][2] - first["a"][2]
            qw = quantum(first["a"][2]) + quantum(last["b"][2]) + max(s.get("wd", 0.0) for s in chain)
            if df > qf and dw >= -qw:
                parts.append((df, dw, qf, qw))
    return parts, raw_checks


def estimate_ratio(segs, plan):
    """Weekly pp per 5h pp with rounding bounds and confidence, or (None, reason).

    Publishes a best-effort estimate for positive observed paired movement,
    including a detail-only result when rounding permits zero weekly movement.
    Switches to precise only when
    the stricter movement and relative-spread gates are met.
    """
    parts, raw_checks = _chain_probe_parts(segs, plan)
    clean = _estimate_parts(parts, raw_checks)
    if clean[1] in ("ok", "inconsistent"):
        return clean

    # Both legacy and current writers froze b before the rejected point.
    # Keep these prefixes isolated, even across matching weekly endpoints.
    # Check them against any new movement and never upgrade them to precise.
    prefixes = [dict(s, bad=False, closed=True) for s in segs if s.get("bad")]
    extra, checks = _chain_probe_parts(prefixes, plan)
    if extra:
        est, status = _estimate_parts(parts + extra, raw_checks + checks)
        if status == "ok":
            return (*est[:3], "preliminary"), status
    return clean


def _estimate_parts(parts, raw_checks):
    if not parts:
        return None, "insufficient"
    DF, DW, QF, QW = (sum(p[i] for p in parts) for i in range(4))
    if DF <= QF or DW <= 0:
        return None, "insufficient"
    k = DW / DF
    if k <= 0 or k > 1.0:
        return None, "insufficient"
    lo, hi = segment_interval(DF, DW, QF, QW)
    if not (0 <= lo <= k <= hi <= 1.0):
        return None, "insufficient"
    intervals = [segment_interval(*p) for p in raw_checks]
    strict_consistent = all(not (phi < lo or plo > hi) for plo, phi in intervals)
    if not strict_consistent:
        if lo == 0 or not raw_checks:
            return None, "inconsistent"
        pks = [p[1] / p[0] for p in raw_checks]
        min_pk, max_pk = min(pks), max(pks)
        if min_pk <= 0 or max_pk / min_pk > MAX_SEGMENT_VARIANCE_RATIO:
            return None, "inconsistent"
        emp_lo = min(lo, min_pk, *(plo for plo, _ in intervals if plo > 0))
        emp_hi = min(1.0, max(hi, max_pk, *(phi for _, phi in intervals)))
        if not (0 < emp_lo <= k <= emp_hi <= 1.0):
            return None, "inconsistent"
        return (k, emp_lo, emp_hi, "preliminary"), "ok"
    if lo == 0:
        return (k, lo, hi, "preliminary"), "weak"
    confidence = "precise" if DF >= MIN_TOTAL_DF and (hi - lo) / k <= MAX_REL_SPREAD else "preliminary"
    return (k, lo, hi, confidence), "ok"


def build_pair_ruler(state, ref, acct, five, week, now, include_ids=False, *, allow_cached=False):
    """Derived weekly ruler for one verified pair; only aggregate numbers, no history."""
    ids = [str(five["id"]), str(week["id"])]
    base = {"fiveHourId": five["id"], "weeklyId": week["id"]} if include_ids else {}
    point = paired_point_for(acct, five, week, now, allow_idle=True, allow_cached=allow_cached)
    if point is None:
        return {"status": "unavailable", **base}
    obs, five, week, fu, wu, fr, wr = point
    is_cached = acct.get("status") != "available" or acct.get("cached") is True
    if is_cached and wr <= now:
        return {"status": "unavailable", **base}
    key = pair_storage_key(ref, acct, ids[0], ids[1])
    arch = state.get("pairs", {}).get(key) or {}
    if arch.get("ids") != ids:
        return {"status": "insufficient", **base}
    plan = acct.get("plan")
    segs = arch.get("segs", [])
    est, status = estimate_ratio(segs, plan)
    if est is None:
        return {"status": status, **base}
    k, lo, hi, confidence = est
    out = {"status": status, "confidence": confidence, "fiveHourId": five["id"], "weeklyId": week["id"],
           "slotPct": round(100 * k, 3), "slotLow": round(100 * lo, 3), "slotHigh": round(100 * hi, 3)}
    if status == "weak" or fu == 0 or is_cached:
        return out  # No active slot on an idle, sliding, or cached clock.
    seg = segs[-1] if segs else None
    if seg is not None and not seg.get("bad") and same_identity(seg, plan, fr, wr):
        _, af, aw = seg["a"]
        qf, qw = quantum(af), quantum(aw) + seg.get("wd", 0.0)
        opened = max(0.0, aw - k * af)
        o_lo = max(0.0, aw - qw - hi * (af + qf))
        o_hi = min(wu + quantum(wu), aw + qw - lo * max(0.0, af - qf))
        if o_lo <= opened <= o_hi and (confidence == "preliminary" or o_hi - o_lo <= MAX_OPEN_SPREAD * 100 * k):
            out["slot"] = {"openedPct": round(opened, 3), "openedLow": round(o_lo, 3),
                           "openedHigh": round(o_hi, 3), "basis": "measured" if af == 0 else "derived"}
    return out


def build_activity(state, refs, running, running_fg, running_details, sanitized, now, sampled_at):
    """Attach only derived, aggregate fields to each sanitized account."""
    for acct in sanitized:
        entry = {
            "running": running.get(acct["key"]),
            "runningFg": running_fg.get(acct["key"]),
            "runningDetails": running_details.get(acct["key"]),
        }
        if acct.get("status") != "available" and acct.get("cached") is not True:
            entry["ruler"] = {"status": "unavailable"}
        else:
            allow_cached = acct.get("cached") is True
            resolved, status = resolve_window_pairs(acct)
            if not resolved:
                entry["ruler"] = {"status": status}
            elif len(resolved) == 1:
                five, week = resolved[0]
                entry["ruler"] = build_pair_ruler(
                    state, refs.get(acct["key"]), acct, five, week, now, allow_cached=allow_cached
                )
            else:
                entry["rulers"] = [
                    build_pair_ruler(
                        state, refs.get(acct["key"]), acct, five, week, now,
                        include_ids=True, allow_cached=allow_cached,
                    )
                    for five, week in resolved
                ]
        acct["activity"] = entry
    return {"version": ACTIVITY_VERSION, "sampledAt": minute_iso(sampled_at) if sampled_at else None}


def pool_refs(raw_accounts, sanitized):
    ordered = sorted(
        raw_accounts,
        key=lambda x: (DEFAULT_ORDER.get(x.get("sourceId") or "", 99), x.get("id", "")),
    )
    kept = [a for a in ordered
            if not (a.get("defaultEnabled") is False and (a.get("report") or {}).get("status") != "available")]
    return {acct["key"]: pool_ref(raw.get("id") or acct["key"]) for raw, acct in zip(kept, sanitized)}


def collect_activity(cfg, paseo_bin, raw_accounts, sanitized, now, agents_fn=list_agents):
    if cfg.get("activity", True) is False:
        return None
    path = os.path.expanduser(cfg.get("activityStateFile") or DEFAULT_ACTIVITY_STATE)
    state = load_json(path) or {}
    cadence = int(cfg.get("activitySampleSeconds", ACTIVITY_SAMPLE_SEC))
    last = state.get("running") or {}
    if last.get("at") and "fgCounts" in last and "details" in last and 0 <= now - last["at"] < cadence:
        running = last.get("counts") or {}
        running_fg = last.get("fgCounts") or {}
        running_details = last.get("details") or {}
        sampled_at = last["at"]
    else:
        agents = agents_fn(paseo_bin)
        running, running_fg, running_details = count_running(agents, raw_accounts, sanitized)
        sampled_at = now if agents is not None else last.get("at")
        if agents is not None:
            state["running"] = {"at": now, "counts": running, "fgCounts": running_fg, "details": running_details}
    refs = pool_refs(raw_accounts, sanitized)
    record_pairs(state, refs, sanitized, now)
    if sampled_at is None or not (-FUTURE_SKEW_SEC <= now - sampled_at <= RUNNING_FRESH_SEC):
        running = {a["key"]: None for a in sanitized}
        running_fg = {a["key"]: None for a in sanitized}
        running_details = {a["key"]: None for a in sanitized}
    meta = build_activity(state, refs, running, running_fg, running_details, sanitized, now, sampled_at)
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


def has_usage_data(acct):
    return bool(acct.get("windows") or acct.get("balances") or acct.get("details"))


def _last_known_ts(entry):
    if not isinstance(entry, dict):
        return None
    ts = parse_iso(entry.get("successfulAt") or entry.get("observedAt"))
    if ts is not None:
        return ts
    saved = entry.get("savedAt")
    return float(saved) if type(saved) in (int, float) else None


def apply_last_known(cfg, raw_accounts, sanitized, now):
    """Persist sanitized snapshots of available pools and fill empty unavailable pools."""
    ttl = int(cfg.get("lastKnownTtlSeconds", LAST_KNOWN_TTL_SEC))
    if ttl <= 0:
        return
    path = os.path.expanduser(cfg.get("lastKnownFile") or DEFAULT_LAST_KNOWN)
    try:
        raw_state = load_json(path)
    except (OSError, ValueError):
        raw_state = {}
    pools = raw_state.get("pools") if isinstance(raw_state, dict) and isinstance(raw_state.get("pools"), dict) else {}
    pools = dict(pools)
    refs = pool_refs(raw_accounts, sanitized)
    changed = not (isinstance(raw_state, dict) and raw_state.get("v") == LAST_KNOWN_VERSION)

    for acct in sanitized:
        ref = refs.get(acct["key"])
        if ref is None:
            continue
        if acct.get("status") == "available" and has_usage_data(acct):
            succ = acct.get("successfulAt") or acct.get("fetchedAt")
            obs_ts = parse_iso(succ or acct.get("observedAt"))
            saved_at = obs_ts if obs_ts is not None and obs_ts <= now + FUTURE_SKEW_SEC else now
            entry = {
                "savedAt": saved_at,
                "plan": acct.get("plan"),
                "successfulAt": succ,
                "observedAt": acct.get("observedAt"),
                "windows": [dict(w) for w in (acct.get("windows") or []) if isinstance(w, dict)],
                "balances": [dict(b) for b in (acct.get("balances") or []) if isinstance(b, dict)],
                "details": [dict(d) for d in (acct.get("details") or []) if isinstance(d, dict)],
            }
            if pools.get(ref) != entry:
                pools[ref] = entry
                changed = True
        elif acct.get("status") != "available" and not has_usage_data(acct):
            entry = pools.get(ref)
            if not isinstance(entry, dict) or not has_usage_data(entry):
                continue
            entry_ts = _last_known_ts(entry)
            if entry_ts is None or not (-FUTURE_SKEW_SEC <= now - entry_ts <= ttl):
                continue
            if acct.get("plan") is None:
                acct["plan"] = entry.get("plan")
            if acct.get("successfulAt") is None:
                acct["successfulAt"] = entry.get("successfulAt")
            if acct.get("observedAt") is None:
                acct["observedAt"] = entry.get("observedAt")
            acct["windows"] = [dict(w) for w in (entry.get("windows") or []) if isinstance(w, dict)]
            acct["balances"] = [dict(b) for b in (entry.get("balances") or []) if isinstance(b, dict)]
            acct["details"] = [dict(d) for d in (entry.get("details") or []) if isinstance(d, dict)]
            acct["cached"] = True

    for ref in list(pools):
        ts = _last_known_ts(pools[ref])
        if ts is None or now - ts > ttl:
            del pools[ref]
            changed = True

    if changed:
        try:
            atomic_write(
                path,
                json.dumps({"v": LAST_KNOWN_VERSION, "pools": pools}, separators=(",", ":")).encode(),
                mode=0o600,
            )
        except OSError:
            pass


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
    now = time.time()
    accounts = sanitize(raw)
    apply_last_known(cfg, raw, accounts, now)
    activity = collect_activity(cfg, paseo_bin, raw, accounts, now)
    # Digest covers top-level activity too: disabling it changes the digest so the next
    # run republishes without activity instead of waiting for the heartbeat, and the
    # minute `sampledAt` keeps the FG/BG running counts' freshness current (~60s cadence).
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
