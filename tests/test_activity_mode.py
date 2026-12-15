import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "collector"))

import collect  # noqa: E402

INDEX_HTML = os.path.join(REPO_ROOT, "server", "index.html")
T0 = 1_800_000_000  # minute aligned


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def raw_account(src, used, observed, reset=T0 + 3 * 3600, rid=None, status="available"):
    return {
        "id": rid or f"{src}:secret-raw-id",
        "sourceId": src,
        "sourceLabel": src.title(),
        "account": {"label": "user@example.com"},
        "fetchedAt": iso(observed),
        "successfulAt": iso(observed),
        "report": {
            "status": status,
            "observedAt": iso(observed),
            "windows": [{"id": "five_hour", "label": "Session", "usedPct": used,
                         "resetsAt": iso(reset), "durationSeconds": 18000}],
        },
    }


def raw_pair(src, five, weekly, observed, five_reset, weekly_reset, plan, status="available"):
    """Real `paseo usage ls --json` shape: one 5h and one weekly window per pool."""
    raw = raw_account(src, five, observed, status=status)
    raw["report"]["planLabel"] = plan
    raw["report"].pop("observedAt")   # live reports carry no observedAt; successfulAt is used
    raw["report"]["windows"] = [
        {"id": "five_hour", "label": "5-hour", "shortLabel": "5h", "summary": True, "usedPct": five,
         "remainingPct": 100 - five, "resetsAt": None if five_reset is None else iso(five_reset).replace("Z", ".000Z"),
         "durationSeconds": 18000, "tone": "ok"},
        {"id": "weekly", "label": "Weekly", "shortLabel": "wk", "summary": True, "usedPct": weekly,
         "remainingPct": 100 - weekly, "resetsAt": iso(weekly_reset), "durationSeconds": 604800, "tone": "ok"},
    ]
    return raw


def raw_antigravity(observed, *, gem_5h=4.01, gem_wk=1.67, gem_fr=None, gem_wr=None,
                    tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=None, plan=None, status="available",
                    src="antigravity", extra_windows=()):
    """Real `paseo usage ls --json` Antigravity shape with Gemini and 3p pairs."""
    raw = raw_account(src, gem_5h, observed, status=status)
    raw["report"]["planLabel"] = plan
    raw["report"].pop("observedAt")
    raw["report"]["windows"] = [
        {"id": "gemini-weekly", "label": "Gemini · Weekly", "usedPct": gem_wk, "remainingPct": 100 - gem_wk,
         "resetsAt": None if gem_wr is None else iso(gem_wr), "durationSeconds": 604800,
         "tone": "ok", "summary": True, "shortLabel": "Gemini wk"},
        {"id": "gemini-5h", "label": "Gemini · 5h", "usedPct": gem_5h, "remainingPct": 100 - gem_5h,
         "resetsAt": None if gem_fr is None else iso(gem_fr), "durationSeconds": 18000, "tone": "ok"},
        {"id": "3p-weekly", "label": "Claude and GPT · Weekly", "usedPct": tp_wk, "remainingPct": 100 - tp_wk,
         "resetsAt": None if tp_wr is None else iso(tp_wr), "durationSeconds": 604800, "tone": "ok"},
        {"id": "3p-5h", "label": "Claude and GPT · 5h", "usedPct": tp_5h, "remainingPct": 100 - tp_5h,
         "resetsAt": None if tp_fr is None else iso(tp_fr), "durationSeconds": 18000, "tone": "ok"},
        *extra_windows,
    ]
    return raw


AGENTS = {
    "agents": [
        # running, agent FG flag but in a BG workspace -> BG
        {"id": "agent-uuid-1", "name": "secret project task", "provider": "claude/opus", "status": "running",
         "cwd": "~/secret-project", "workspaceId": "wks_secret", "background": False, "backgroundWork": False},
        # running, agent-level background flag -> BG
        {"id": "agent-uuid-5", "provider": "claude", "status": "running", "background": True, "workspaceId": "wks_fg"},
        # running FG agent in FG workspace -> ignored, even with backgroundWork true
        {"id": "agent-uuid-6", "provider": "claude", "status": "running", "background": False,
         "backgroundWork": True, "workspaceId": "wks_fg"},
        {"id": "agent-uuid-2", "provider": "claude", "status": "idle", "background": True, "workspaceId": "wks_secret"},
        {"id": "agent-uuid-3", "provider": "claude-lean/opus", "status": "running", "background": True},
        {"id": "agent-uuid-4", "provider": "codex/gpt", "status": "closed", "workspaceId": "wks_fg"},
    ],
    "workspaces": [
        {"workspaceId": "wks_secret", "name": "secret-project", "background": True},
        {"workspaceId": "wks_fg", "background": False},
    ],
}


class ActivityCollectorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = {"activityStateFile": os.path.join(self.dir, "a.json")}

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_at(self, raws, now, agents=AGENTS):
        accts = collect.sanitize(raws)
        meta = collect.collect_activity(self.cfg, "paseo", raws, accts, now, agents_fn=lambda _b: agents)
        return meta, {a["key"]: a for a in accts}

    def test_running_counts_exact_provider_only_and_zero_is_zero(self):
        raws = [raw_account("claude", 10, T0), raw_account("codex", 5, T0)]
        _, acc = self.run_at(raws, T0 + 30)
        self.assertEqual(acc["claude"]["activity"]["running"], 2)  # BG only; FG + claude-lean not counted
        self.assertEqual(acc["codex"]["activity"]["running"], 0)

    def test_ambiguous_multi_pool_and_listing_failure_are_unavailable(self):
        raws = [raw_account("claude", 10, T0, rid="claude:a"), raw_account("claude", 20, T0, rid="claude:b"),
                raw_account("codex", 5, T0)]
        _, acc = self.run_at(raws, T0 + 30)
        self.assertIsNone(acc["claude"]["activity"]["running"])
        self.assertIsNone(acc["claude#2"]["activity"]["running"])
        self.assertEqual(acc["codex"]["activity"]["running"], 0)
        _, acc = self.run_at([raw_account("codex", 5, T0)], T0 + 200, agents=None)
        self.assertIsNone(acc["codex"]["activity"]["running"])

    def test_running_fg_ignored_and_unknown_metadata_is_unavailable(self):
        raws = [raw_account("claude", 10, T0), raw_account("codex", 5, T0)]
        fg_only = {"agents": [{"provider": "claude", "status": "running", "background": False,
                               "backgroundWork": True, "workspaceId": "w"}],
                   "workspaces": [{"workspaceId": "w", "background": False}]}
        cases = {
            "fg": (fg_only, 0),
            "missing agent flag": ({"agents": [{"provider": "claude", "status": "running", "workspaceId": "w"}],
                                    "workspaces": fg_only["workspaces"]}, None),
            "unlisted workspace": ({"agents": [{"provider": "claude", "status": "running", "background": False,
                                                "workspaceId": "gone"}], "workspaces": fg_only["workspaces"]}, None),
            "no workspace id": ({"agents": [{"provider": "claude", "status": "running", "background": False}],
                                 "workspaces": []}, None),
            "non-bool ws flag": ({"agents": fg_only["agents"],
                                  "workspaces": [{"workspaceId": "w", "background": "yes"}]}, None),
            "missing workspaces": ({"agents": fg_only["agents"]}, None),
        }
        for i, (name, (snap, want)) in enumerate(cases.items()):
            with self.subTest(name):
                _, acc = self.run_at(raws, T0 + 120 * i, agents=snap)
                self.assertEqual(acc["claude"]["activity"]["running"], want)
                if name != "missing workspaces":
                    self.assertEqual(acc["codex"]["activity"]["running"], 0)

    def test_running_count_not_live_after_missed_polls(self):
        raws = [raw_account("claude", 10, T0)]
        _, acc = self.run_at(raws, T0)
        self.assertEqual(acc["claude"]["activity"]["running"], 2)
        _, acc = self.run_at(raws, T0 + 150, agents=None)   # listing fails, last sample 150s old
        self.assertIsNone(acc["claude"]["activity"]["running"])

    def feed(self, points, start=T0, fr=None, wr=None, src="codex", plan="plus", step=600):
        """points: [(five_used, weekly_used)], one fresh observation per `step` seconds."""
        acc = None
        fr = fr or start + 4 * 3600
        wr = wr or start + 5 * 86400
        for i, (f, w) in enumerate(points):
            t = start + i * step
            _, acc = self.run_at([raw_pair(src, f, w, t, fr, wr, plan)], t + 5)
        return acc[src]["activity"]["ruler"]

    def test_ruler_from_integer_pairs_with_rounding_bounds_and_measured_opening(self):
        # 5h 0 -> 60 while weekly 20 -> 32: ~20pp weekly per full 5h, integer reports.
        pts = [(f, 20 + f // 5) for f in range(0, 61, 5)]
        r = self.feed(pts)
        self.assertEqual(r["status"], "ok")
        self.assertEqual((r["fiveHourId"], r["weeklyId"]), ("five_hour", "weekly"))
        self.assertAlmostEqual(r["slotPct"], 20.0)
        self.assertLess(r["slotLow"], 20.0)
        self.assertGreater(r["slotHigh"], 20.0)
        self.assertLessEqual((r["slotHigh"] - r["slotLow"]) / r["slotPct"], collect.MAX_REL_SPREAD)
        self.assertEqual(r["slot"]["basis"], "measured")
        self.assertEqual(r["slot"]["openedPct"], 20)

    def test_no_hardcoded_ratio_and_derived_opening(self):
        # 3:1 ratio over two 5h windows of the same week; the current window opened at f=30.
        wr = T0 + 5 * 86400
        self.feed([(f, 10 + f * 3 // 10) for f in range(0, 51, 10)], fr=T0 + 4 * 3600, wr=wr)
        start = T0 + 6 * 3600
        r = self.feed([(30 + f, 40 + (30 + f) * 3 // 10) for f in range(0, 41, 10)],
                      start=start, fr=start + 3 * 3600, wr=wr)
        self.assertEqual(r["status"], "ok")
        self.assertAlmostEqual(r["slotPct"], 30.0, delta=1.5)
        self.assertEqual(r["slot"]["basis"], "derived")
        self.assertAlmostEqual(r["slot"]["openedPct"], 49 - 30 * r["slotPct"] / 100, places=3)
        self.assertLessEqual(r["slot"]["openedLow"], r["slot"]["openedPct"])
        self.assertLessEqual(r["slot"]["openedPct"], r["slot"]["openedHigh"])

    def test_too_little_or_too_coarse_movement_is_insufficient(self):
        self.assertEqual(self.feed([(0, 20), (10, 21), (20, 22)])["status"], "insufficient")
        # same data at a ~10:1 ratio is still too coarse after integer rounding
        self.assertEqual(self.feed([(f, 40 + f // 10) for f in range(0, 61, 5)], start=T0 + 43200)["status"],
                         "insufficient")
        # 60pp of 5h but weekly moved 2pp: integer rounding makes the ratio indefensible
        self.assertEqual(self.feed([(0, 20), (30, 21), (60, 22)], start=T0 + 86400)["status"], "insufficient")

    def test_reset_inside_identity_and_changed_reset_start_new_segments(self):
        self.feed([(0, 20), (30, 23), (60, 26)])
        # usage drop under the same reset identity: anomaly, segment discarded
        r = self.feed([(10, 26)], start=T0 + 7200, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)
        self.assertEqual(r["status"], "insufficient")
        state = json.loads(read(self.cfg["activityStateFile"]))
        segs = list(state["pairs"].values())[0]["segs"]
        self.assertTrue(segs[-1].get("bad"))
        # a different 5h reset is a new segment, never stitched onto the old one
        r = self.feed([(0, 26), (30, 29)], start=T0 + 5 * 3600, fr=T0 + 9 * 3600, wr=T0 + 5 * 86400)
        segs = list(json.loads(read(self.cfg["activityStateFile"]))["pairs"].values())[0]["segs"]
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[-1]["a"][1:], [0, 26])
        self.assertEqual(r["status"], "insufficient")

    def test_plan_change_does_not_mix_ratios(self):
        self.feed([(f, 20 + f // 10) for f in range(0, 61, 10)], plan="plus")
        r = self.feed([(0, 30), (5, 30)], start=T0 + 6 * 3600, fr=T0 + 10 * 3600, plan="pro")
        self.assertEqual(r["status"], "insufficient")

    def test_inconsistent_segments_are_rejected(self):
        wr = T0 + 5 * 86400
        self.feed([(0, 10), (50, 15), (100 - 1, 20)], fr=T0 + 4 * 3600, wr=wr, step=1800)
        start = T0 + 6 * 3600
        r = self.feed([(0, 30), (50, 55), (90, 75)], start=start, fr=start + 4 * 3600, wr=wr, step=1800)
        self.assertEqual(r["status"], "inconsistent")

    def test_saturated_5h_and_stale_or_cached_observations_do_not_extend(self):
        self.feed([(0, 20), (40, 24)])
        self.feed([(100, 30)], start=T0 + 1800, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)            # capped: closed, endpoint stays at 40
        segs = list(json.loads(read(self.cfg["activityStateFile"]))["pairs"].values())[0]["segs"]
        self.assertEqual(segs[-1]["b"][1:], [40, 24])
        self.assertTrue(segs[-1]["closed"])
        # cached provider observation (same observedAt) is not a new sample
        raws = [raw_pair("claude", 10, 5, T0, T0 + 3600, T0 + 86400, "Pro")]
        for i in range(3):
            self.run_at(raws, T0 + i * 60)
        state = json.loads(read(self.cfg["activityStateFile"]))
        self.assertEqual(sum(len(p["segs"]) for p in state["pairs"].values()), 2)

    def test_missing_or_unverified_resets_and_unavailable_publish_no_ruler(self):
        cases = {
            "null 5h reset": dict(fr=None),
            "5h reset beyond 5h": dict(fr=T0 + 6 * 3600),
            "past weekly reset": dict(wr=T0 - 60),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                fr = kw.get("fr", T0 + 3600) if "fr" in kw else T0 + 3600
                wr = kw.get("wr", T0 + 86400)
                _, acc = self.run_at([raw_pair("claude", 10, 5, T0, fr, wr, "Pro")], T0 + 5)
                self.assertEqual(acc["claude"]["activity"]["ruler"], {"status": "unavailable"})
        _, acc = self.run_at([raw_pair("claude", 10, 5, T0, T0 + 3600, T0 + 86400, "Pro", status="error")], T0)
        self.assertEqual(acc["claude"]["activity"]["ruler"], {"status": "unavailable"})

    def test_antigravity_verified_pairs_measured_independently(self):
        gem_fr, gem_wr = T0 + 4 * 3600, T0 + 5 * 86400
        tp_fr, tp_wr = T0 + 3 * 3600, T0 + 6 * 86400
        # Phase 1: Gemini active (20pp/slot), 3p unused (resetsAt=None) -> Gemini measures, 3p unavailable
        acc = None
        for i, f in enumerate(range(0, 61, 10)):
            t = T0 + i * 600
            raw = raw_antigravity(t, gem_5h=f + 0.125, gem_wk=2.25 + f * 0.2, gem_fr=gem_fr, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t + 5)
        act = acc["antigravity"]["activity"]
        self.assertNotIn("ruler", act)
        rulers = {r["weeklyId"]: r for r in act["rulers"]}
        self.assertEqual(set(rulers), {"gemini-weekly", "3p-weekly"})
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")
        self.assertEqual(rulers["gemini-weekly"]["fiveHourId"], "gemini-5h")
        self.assertAlmostEqual(rulers["gemini-weekly"]["slotPct"], 20.0, delta=0.5)
        self.assertEqual(rulers["3p-weekly"], {"status": "unavailable", "fiveHourId": "3p-5h", "weeklyId": "3p-weekly"})
        # Phase 2: 3p becomes active with its own independent ratio (10pp/slot)
        for i, f in enumerate(range(0, 61, 10)):
            t = T0 + 4200 + i * 600
            raw = raw_antigravity(t, gem_5h=60.125, gem_wk=14.25, gem_fr=gem_fr, gem_wr=gem_wr,
                                  tp_5h=float(f), tp_wk=29.75 + f * 0.1, tp_fr=tp_fr, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t + 5)
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")
        self.assertAlmostEqual(rulers["gemini-weekly"]["slotPct"], 20.0, delta=0.5)
        self.assertEqual(rulers["3p-weekly"]["status"], "ok")
        self.assertEqual(rulers["3p-weekly"]["fiveHourId"], "3p-5h")
        self.assertAlmostEqual(rulers["3p-weekly"]["slotPct"], 10.0, delta=0.5)
        self.assertEqual(rulers["3p-weekly"]["slot"]["basis"], "measured")
        # Phase 3: Anomaly (decrease) on 3p invalidates ONLY 3p, never Gemini
        t_bad = T0 + 8400
        raw = raw_antigravity(t_bad, gem_5h=65.125, gem_wk=15.25, gem_fr=gem_fr, gem_wr=gem_wr,
                              tp_5h=10.0, tp_wk=35.75, tp_fr=tp_fr, tp_wr=tp_wr)
        _, acc = self.run_at([raw], t_bad + 5)
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")
        self.assertEqual(rulers["3p-weekly"]["status"], "insufficient")
        # Verify no raw account identity leaked into published payload or local state
        published = json.dumps(acc["antigravity"])
        stored = read(self.cfg["activityStateFile"])
        for secret in ("secret-raw-id", "user@example.com"):
            self.assertNotIn(secret, published)
            self.assertNotIn(secret, stored)

    def test_unknown_multi_window_shapes_and_unmapped_providers_are_suppressed(self):
        gem_fr, gem_wr = T0 + 3600, T0 + 86400
        tp_fr, tp_wr = T0 + 2 * 3600, T0 + 2 * 86400
        cases = {
            "unmapped provider with antigravity window IDs": raw_antigravity(
                T0, gem_fr=gem_fr, gem_wr=gem_wr, tp_fr=tp_fr, tp_wr=tp_wr, src="other"),
            "antigravity with extra unknown 5h window": raw_antigravity(
                T0, gem_fr=gem_fr, gem_wr=gem_wr, tp_fr=tp_fr, tp_wr=tp_wr,
                extra_windows=({"id": "extra-5h", "label": "Extra · 5h", "usedPct": 5,
                                "resetsAt": iso(gem_fr), "durationSeconds": 18000},)),
            "antigravity with extra unknown weekly window": raw_antigravity(
                T0, gem_fr=gem_fr, gem_wr=gem_wr, tp_fr=tp_fr, tp_wr=tp_wr,
                extra_windows=({"id": "extra-weekly", "label": "Extra · Weekly", "usedPct": 5,
                                "resetsAt": iso(gem_wr), "durationSeconds": 604800},)),
            "antigravity with duplicate gemini-5h ID": raw_antigravity(
                T0, gem_fr=gem_fr, gem_wr=gem_wr, tp_fr=tp_fr, tp_wr=tp_wr,
                extra_windows=({"id": "gemini-5h", "label": "Gemini · 5h", "usedPct": 5,
                                "resetsAt": iso(gem_fr), "durationSeconds": 18000},)),
        }
        # Labels/order/duration alone must never match unknown IDs on antigravity
        label_only = raw_antigravity(T0, gem_fr=gem_fr, gem_wr=gem_wr, tp_fr=tp_fr, tp_wr=tp_wr)
        for w, new_id in zip(label_only["report"]["windows"], ("foo-wk", "foo-5h", "bar-wk", "bar-5h")):
            w["id"] = new_id
        cases["antigravity with matching labels but unknown IDs"] = label_only
        # Claude with an extra scoped weekly window remains ambiguous
        claude_scoped = raw_pair("claude", 10, 5, T0, gem_fr, gem_wr, "Pro")
        claude_scoped["report"]["windows"].append(
            {"id": "weekly_model_opus", "label": "Opus · Weekly", "usedPct": 1,
             "resetsAt": iso(gem_wr), "durationSeconds": 604800})
        cases["claude with scoped weekly window"] = claude_scoped

        for name, raw in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as td:
                cfg = {"activityStateFile": os.path.join(td, "a.json")}
                accts = collect.sanitize([raw])
                collect.collect_activity(cfg, "paseo", [raw], accts, T0 + 5, agents_fn=lambda _b: AGENTS)
                acct = accts[0]
                self.assertEqual(acct["activity"]["ruler"], {"status": "ambiguous"})
                self.assertNotIn("rulers", acct["activity"])
                state = json.loads(read(cfg["activityStateFile"]))
                self.assertEqual(state.get("pairs"), {})

    def test_antigravity_partial_pair_and_wrong_duration_handled_safely(self):
        # Only gemini pair present (3p-5h omitted): single verified pair still works
        gem_fr, gem_wr = T0 + 4 * 3600, T0 + 5 * 86400
        acc = None
        for i, f in enumerate(range(0, 61, 10)):
            t = T0 + i * 600
            raw = raw_antigravity(t, gem_5h=float(f), gem_wk=10.0 + f * 0.2, gem_fr=gem_fr, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=gem_wr)
            raw["report"]["windows"] = [w for w in raw["report"]["windows"] if w["id"] != "3p-5h"]
            _, acc = self.run_at([raw], t + 5)
        self.assertEqual(acc["antigravity"]["activity"]["ruler"]["status"], "ok")
        self.assertEqual(acc["antigravity"]["activity"]["ruler"]["weeklyId"], "gemini-weekly")
        # Wrong durationSeconds on gemini-5h: not paired as 5h
        raw = raw_antigravity(T0 + 7200, gem_5h=10, gem_wk=12, gem_fr=gem_fr, gem_wr=gem_wr,
                              tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=gem_wr)
        for w in raw["report"]["windows"]:
            if w["id"] in ("gemini-5h", "3p-5h"):
                w["durationSeconds"] = 3600
        _, acc = self.run_at([raw], T0 + 7205)
        self.assertEqual(acc["antigravity"]["activity"]["ruler"], {"status": "unpaired"})

    def test_legacy_v1_series_dropped_and_archive_bounded(self):
        with open(self.cfg["activityStateFile"], "w") as f:
            json.dump({"pools": {"x": {"five_hour": [{"t": T0, "u": 1, "r": T0}]}}, "preciseTimes": True}, f)
        for i in range(collect.MAX_SEGMENTS + 10):
            t = T0 + i * 3600
            self.run_at([raw_pair("codex", 10, 5 + i * 0.01, t, t + 3600, T0 + 6 * 86400, "plus")], t)
        state = json.loads(read(self.cfg["activityStateFile"]))
        self.assertNotIn("pools", state)
        self.assertEqual(state["v"], collect.ACTIVITY_VERSION)
        segs = list(state["pairs"].values())[0]["segs"]
        self.assertLessEqual(len(segs), collect.MAX_SEGMENTS)
        self.assertEqual(set(segs[0]), {"p", "fr", "wr", "a", "b"})

    def test_quantum(self):
        self.assertEqual(collect.quantum(3), 0.5)
        self.assertEqual(collect.quantum(3.0), 0.5)
        self.assertAlmostEqual(collect.quantum(3.5), 0.05)
        self.assertLess(collect.quantum(29.783689975738525), 1e-5)

    def test_no_identity_or_agent_detail_published_or_stored(self):
        raws = [raw_account("claude", 10, T0)]
        meta, acc = self.run_at(raws, T0)
        published = json.dumps({"activity": meta, "accounts": list(acc.values())})
        stored = read(self.cfg["activityStateFile"])
        for secret in ("secret-raw-id", "agent-uuid", "secret project", "secret-project", "wks_secret",
                       "user@example.com"):
            self.assertNotIn(secret, published)
            self.assertNotIn(secret, stored)
        self.assertEqual(oct(os.stat(self.cfg["activityStateFile"]).st_mode & 0o777), "0o600")
        self.assertEqual(set(acc["claude"]["activity"]), {"running", "ruler"})

    def test_activity_can_be_disabled(self):
        self.cfg["activity"] = False
        meta, acc = self.run_at([raw_account("claude", 10, T0)], T0)
        self.assertIsNone(meta)
        self.assertNotIn("activity", acc["claude"])

    def test_sampling_cadence_reuses_recent_listing(self):
        calls = []
        raws = [raw_account("claude", 10, T0)]
        for t in (T0, T0 + 20, T0 + 65):
            accts = collect.sanitize(raws)
            collect.collect_activity(dict(self.cfg, activitySampleSeconds=60), "paseo", raws, accts, t,
                                     agents_fn=lambda _b: calls.append(1) or AGENTS)
        self.assertEqual(len(calls), 2)


FAKE_PASEO = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:2] == ["usage", "ls"]:
    assert "--refresh" not in a
    print(open(os.environ["FAKE_USAGE"]).read())
elif a[:1] == ["ls"]:
    print(json.dumps([{"id": "x", "provider": "claude", "status": "running", "background": True, "workspaceId": "w"}]))
elif a[:2] == ["workspace", "ls"]:
    print(json.dumps([{"workspaceId": "w", "background": True}]))
else:
    sys.exit(2)
"""


class CollectorMainTests(unittest.TestCase):
    def test_disabling_activity_clears_published_activity_on_next_run(self):
        import time
        d = tempfile.mkdtemp()
        try:
            fake = os.path.join(d, "paseo")
            with open(fake, "w") as f:
                f.write(FAKE_PASEO)
            os.chmod(fake, 0o755)
            usage = os.path.join(d, "usage.json")
            with open(usage, "w") as f:
                json.dump([raw_account("claude", 10, int(time.time()))], f)
            out = os.path.join(d, "out.json")
            cfg = {"paseoBin": fake, "output": out, "stateFile": os.path.join(d, "push.json"),
                   "activityStateFile": os.path.join(d, "act.json"), "heartbeatSeconds": 3600}
            cfg_path = os.path.join(d, "cfg.json")
            env = dict(os.environ, FAKE_USAGE=usage)
            collector = os.path.join(REPO_ROOT, "collector", "collect.py")
            for enabled in (True, False):
                with open(cfg_path, "w") as f:
                    json.dump(dict(cfg, activity=enabled), f)
                subprocess.run([sys.executable, collector, "--config", cfg_path], check=True, env=env,
                               capture_output=True)
                doc = json.loads(read(out))
                if enabled:
                    self.assertEqual(doc["accounts"][0]["activity"]["running"], 1)
                    self.assertIn("activity", doc)
                else:
                    self.assertNotIn("activity", doc)
                    self.assertNotIn("activity", doc["accounts"][0])
        finally:
            shutil.rmtree(d)


HARNESS = """
const navigator = {language: %(lang)s};
const store = {%(store)s};
const localStorage = {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }};
const fetch = () => new Promise(() => {});
const setInterval = () => {};
function element() {
  return {children: [], style: {}, className: "",
    append(...n) { this.children.push(...n); }, replaceChildren() { this.children = []; },
    setAttribute() {}};
}
const elements = new Map();
const document = {documentElement: {}, createElement: element, addEventListener() {},
  getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); }};
const _now = Date.now();
const _iso = ms => new Date(ms).toISOString();
"""

DOC = """
const H = 3600000;
const five = (used, resetIn) => ({id: "five_hour", label: "Session", usedPct: used, remainingPct: 100 - used,
  resetsAt: resetIn == null ? null : _iso(_now + resetIn), durationSeconds: 18000});
const weekly = used => ({id: "weekly", label: "Weekly", usedPct: used, remainingPct: 100 - used,
  resetsAt: _iso(_now + 50 * H), durationSeconds: 604800});
const ruler = {status: "ok", fiveHourId: "five_hour", weeklyId: "weekly", slotPct: 10, slotLow: 9.6, slotHigh: 10.4,
  slot: {openedPct: 27, openedLow: 26.5, openedHigh: 27.5, basis: "measured"}};
// 5h window started 2h ago (3h left): 40% elapsed.
const acct = {key: "claude", name: "Claude", status: "available", successfulAt: _iso(_now - 120000),
  activity: {running: 2, ruler}, windows: [five(30, 3 * H), weekly(30)]};
const ag = {key: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 0, rulers: [
    {status: "ok", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly", slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
     slot: {openedPct: 12, openedLow: 11.5, openedHigh: 12.5, basis: "measured"}},
    {status: "unavailable", fiveHourId: "3p-5h", weeklyId: "3p-weekly"},
  ]},
  windows: [{...five(20, 1 * H), id: "gemini-5h"}, {...weekly(16), id: "gemini-weekly"},
            {...five(0, null), id: "3p-5h"}, {...weekly(30), id: "3p-weekly"}]};
const agBoth = {key: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 1, rulers: [
    {status: "ok", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly", slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
     slot: {openedPct: 10, openedLow: 9.5, openedHigh: 10.5, basis: "measured"}},
    {status: "ok", fiveHourId: "3p-5h", weeklyId: "3p-weekly", slotPct: 10, slotLow: 9.6, slotHigh: 10.4,
     slot: {openedPct: 30, openedLow: 29.5, openedHigh: 30.5, basis: "measured"}},
  ]},
  windows: [{...five(25, 2 * H), id: "gemini-5h"}, {...weekly(15), id: "gemini-weekly"},
            {...five(50, 3 * H), id: "3p-5h"}, {...weekly(35), id: "3p-weekly"}]};
const dupRuler = {key: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 0, rulers: [
    {status: "ok", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly", slotPct: 20, slotLow: 19.2, slotHigh: 20.8},
    {status: "ok", fiveHourId: "3p-5h", weeklyId: "gemini-weekly", slotPct: 10, slotLow: 9.6, slotHigh: 10.4},
  ]},
  windows: [{...five(20, 1 * H), id: "gemini-5h"}, {...weekly(16), id: "gemini-weekly"}]};
const meta = (t = _now) => ({version: 2, sampledAt: _iso(t)});
const docs = {
  fresh: {generatedAt: _iso(_now), activity: meta(_now - 60000),
          accounts: [acct, {key: "codex", name: "Codex", status: "available", successfulAt: _iso(_now),
                            activity: {running: 0, ruler: {status: "insufficient"}},
                            windows: [five(10, 4 * H), weekly(20)]}, ag]},
  agBoth: {generatedAt: _iso(_now), activity: meta(_now - 60000), accounts: [agBoth]},
  dupRuler: {generatedAt: _iso(_now), activity: meta(_now - 60000), accounts: [dupRuler]},
  stale: {generatedAt: _iso(_now), activity: meta(_now - 200000), accounts: [acct]},
  future: {generatedAt: _iso(_now), activity: meta(_now + 600000),
          accounts: [{...acct, successfulAt: _iso(_now + 600000)}]},
  oldObs: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, successfulAt: _iso(_now - 700000)}]},
  unavailable: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, status: "error"}]},
  fiveReset: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, windows: [five(30, -60000), weekly(30)]}]},
  noSlot: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, slot: undefined}}}]},
  contradict: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, slot: {openedPct: 5, openedLow: 4.5, openedHigh: 5.5, basis: "derived"}}}}]},
  wide: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, slotLow: 6, slotHigh: 14, slot: undefined}}}]},
  edge: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, windows: [five(30, 3 * H), weekly(96)],
          activity: {running: 1, ruler: {...ruler, slot: {openedPct: 95, openedLow: 94.5, openedHigh: 95.5,
          basis: "measured"}}}}]},
  v1: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now), deltaMinutes: 15},
          accounts: [{...acct, activity: {running: 1, windows: [{id: "five_hour", delta15m: 3.25, status: "ok"}]}}]},
  legacy: {generatedAt: _iso(_now), accounts: [{key: "claude", name: "Claude", status: "available",
          windows: [five(20, 1 * H)]}]},
};
const flat = n => [n.textContent ?? "", ...(n.children || []).map(flat)].join("|");
const nodes = (n, acc = []) => { acc.push(n); (n.children || []).forEach(c => nodes(c, acc)); return acc; };
const shapes = () => nodes(elements.get("app")).filter(n => /\\b(cut|pace|slot|stripe)\\b/.test(n.className))
  .map(n => n.className + "@" + n.style.left + (n.style.width ? "+" + n.style.width : ""));
const out = {};
for (const [k, d] of Object.entries(docs)) {
  render(d);
  out[k] = {cards: elements.get("app").children.map(flat), meta: elements.get("meta").textContent, shapes: shapes()};
}
out.btn = elements.get("modeActivity").textContent;
out.activeBtn = elements.get("modeActivity").className;
document.getElementById("modePaseo").onclick();
out.savedMode = store["paseo-usage-mode"];
render(docs.fresh);
out.afterToggle = {cards: elements.get("app").children.map(flat), shapes: shapes()};
console.log(JSON.stringify(out));
"""


class ActivityRenderTests(unittest.TestCase):
    def setUp(self):
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("node is not installed")
        html = read(INDEX_HTML)
        self.html = html
        self.js = html.split("<script>", 1)[1].split("</script>", 1)[0]

    def run_js(self, lang, store=""):
        script = HARNESS % {"lang": json.dumps(lang), "store": store} + self.js + DOC
        p = subprocess.run([self.node, "-"], input=script, capture_output=True, text=True, check=True)
        return json.loads(p.stdout)

    def test_default_mode_is_original(self):
        out = self.run_js("en")
        joined = " ".join(out["fresh"]["cards"])
        for word in ("BG", "pp", "elapsed", "full 5h"):
            self.assertNotIn(word, joined)
        self.assertEqual(out["fresh"]["shapes"], [])
        self.assertEqual(out["activeBtn"], "btn")

    def test_activity_mode_en(self):
        out = self.run_js("en", '"paseo-usage-mode": "activity"')
        claude, codex, ag = out["fresh"]["cards"]
        self.assertIn("|BG 2|", claude)
        self.assertIn("40% of 5h elapsed · 30% used", claude)
        self.assertIn("1 full 5h ≈ 10pp weekly · this 5h 3 of 10pp · 6.7–7.3 full 5h left", claude)
        self.assertNotIn("15m", claude)
        shapes = out["fresh"]["shapes"]
        paces = [float(x.split("@")[1].rstrip("%")) for x in shapes if x.startswith("pace@")]
        self.assertAlmostEqual(paces[0], 60, places=2)            # 100 - 40% elapsed on the remaining bar
        self.assertIn("stripe@70%+3%", shapes)                    # actual: weekly used 27 -> 30
        self.assertIn("slot@63%+10%", shapes)                     # potential full slot from opening 27
        # claude cuts (10) + antigravity gemini-weekly cuts (5 at 8, 28, 48, 68, 88)
        cuts = sorted(float(x.split("@")[1].rstrip("%")) for x in shapes if x.startswith("cut@"))
        self.assertEqual(cuts, [3, 8, 13, 23, 28, 33, 43, 48, 53, 63, 68, 73, 83, 88, 93])
        # insufficient ratio: plain weekly bar, 5h benchmark still shown
        self.assertIn("20% of 5h elapsed · 10% used", codex)
        self.assertNotIn("full 5h", codex)
        self.assertIn("|BG 0|", codex)
        # multi-pair antigravity: gemini-weekly shows measured ruler + slot, 3p-weekly stays plain
        self.assertIn("80% of 5h elapsed · 20% used", ag)
        self.assertEqual(ag.count("elapsed"), 1)
        self.assertIn("1 full 5h ≈ 20pp weekly · this 5h 4 of 20pp · ≈4.2 full 5h left", ag)
        self.assertEqual(ag.count("full 5h ≈"), 1)
        self.assertIn("stripe@84%+4%", shapes)
        self.assertIn("slot@68%+20%", shapes)
        # both antigravity pairs measured independently: both weekly bars show their own ruler & slot
        both_card = out["agBoth"]["cards"][0]
        self.assertIn("1 full 5h ≈ 20pp weekly · this 5h 5 of 20pp · ≈4.3 full 5h left", both_card)
        self.assertIn("1 full 5h ≈ 10pp weekly · this 5h 5 of 10pp · 6.3–6.8 full 5h left", both_card)
        self.assertIn("stripe@85%+5%", out["agBoth"]["shapes"])
        self.assertIn("slot@70%+20%", out["agBoth"]["shapes"])
        self.assertIn("stripe@65%+5%", out["agBoth"]["shapes"])
        self.assertIn("slot@60%+10%", out["agBoth"]["shapes"])
        # malformed duplicate weeklyId in rulers is suppressed
        self.assertNotIn("full 5h", out["dupRuler"]["cards"][0])
        self.assertFalse(any(x.startswith(("cut", "slot", "stripe")) for x in out["dupRuler"]["shapes"]))
        # BG count stale after ~3 missed polls; overlays depend on the observation instead
        self.assertIn("BG —", out["stale"]["cards"][0])
        self.assertIn("full 5h", out["stale"]["cards"][0])
        for case in ("future", "oldObs", "unavailable"):
            with self.subTest(case):
                self.assertNotIn("elapsed", out[case]["cards"][0])
                self.assertNotIn("full 5h", out[case]["cards"][0])
                self.assertEqual(out[case]["shapes"], [])
        # 5h reset already passed on a stale card: no fake new window, no footprint; ruler still shown
        reset = out["fiveReset"]["cards"][0]
        self.assertNotIn("elapsed", reset)
        self.assertNotIn("this 5h", reset)
        self.assertIn("1 full 5h ≈ 10pp weekly", reset)
        self.assertFalse(any(x.startswith(("slot", "stripe", "pace")) for x in out["fiveReset"]["shapes"]))
        # no opening point: ruler anchored at the current edge, no footprint
        self.assertNotIn("this 5h", out["noSlot"]["cards"][0])
        self.assertIn("cut@60%", out["noSlot"]["shapes"])
        self.assertNotIn("this 5h", out["contradict"]["cards"][0])
        # slot box near the full end is clipped to the bar, not shifted
        self.assertIn("slot@0%+5%", out["edge"]["shapes"])
        # wide bounds: shown as a range, slot equivalents withheld
        self.assertIn("1 full 5h ≈ 6–14pp weekly", out["wide"]["cards"][0])
        self.assertNotIn("full 5h left", out["wide"]["cards"][0])
        # old v1 payload: no stripe, no ruler, no crash
        self.assertNotIn("3.25", out["v1"]["cards"][0])
        self.assertNotIn("full 5h", out["v1"]["cards"][0])
        self.assertIn("Activity data unavailable", out["legacy"]["meta"])
        self.assertIn("BG —", out["legacy"]["cards"][0])
        self.assertEqual(out["btn"], "Activity")
        self.assertEqual(out["activeBtn"], "btn active")
        self.assertEqual(out["savedMode"], "paseo")
        self.assertNotIn("BG", " ".join(out["afterToggle"]["cards"]))
        self.assertEqual(out["afterToggle"]["shapes"], [])

    def test_activity_mode_ko(self):
        out = self.run_js("ko-KR", '"paseo-usage-mode": "activity"')
        claude = out["fresh"]["cards"][0]
        self.assertIn("|BG 2개|", claude)
        self.assertIn("5시간 중 40% 경과 · 30% 사용", claude)
        self.assertIn("5시간 1회분 ≈ 주간 10%p · 이번 5시간 3/10%p · 5시간 6.7–7.3회분 남음", claude)
        self.assertEqual(out["btn"], "활동")

    def test_narrow_width_layout_rules(self):
        m = re.search(r"@media \(max-width: 420px\) \{(.*?)\n  \}", self.html, re.S)
        self.assertIsNotNone(m)
        for rule in ("header { flex-wrap: wrap; }", ".card-title { flex-wrap: wrap; }", ".card-head { flex-wrap: wrap; }"):
            self.assertIn(rule, m.group(1))
        self.assertIn("white-space: nowrap", self.html.split(".act-chip {", 1)[1].split("}", 1)[0])


if __name__ == "__main__":
    unittest.main()
