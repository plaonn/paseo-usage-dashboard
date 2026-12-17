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
        {"id": "agent-uuid-1", "name": "secret project task", "provider": "claude/claude-sonnet-5-5", "thinking": "medium",
         "status": "running", "cwd": "~/secret-project", "workspaceId": "wks_secret", "background": False, "backgroundWork": False},
        # running, agent-level background flag -> BG (bare provider without model, no thinking)
        {"id": "agent-uuid-5", "provider": "claude", "status": "running", "background": True, "workspaceId": "wks_fg"},
        # running FG agent in FG workspace -> FG, even with backgroundWork true
        {"id": "agent-uuid-6", "provider": "claude/claude-opus-5-5", "thinking": "high", "status": "running", "background": False,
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
        self.assertEqual(acc["claude"]["activity"]["running"], 2)    # BG; claude-lean not counted
        self.assertEqual(acc["claude"]["activity"]["runningFg"], 1)  # FG in FG workspace
        self.assertEqual(acc["claude"]["activity"]["runningDetails"], [
            {"kind": "fg", "count": 1, "model": "claude-opus-5-5", "thinking": "high"},
            {"kind": "bg", "count": 1},
            {"kind": "bg", "count": 1, "model": "claude-sonnet-5-5", "thinking": "medium"},
        ])
        self.assertEqual(acc["codex"]["activity"]["running"], 0)
        self.assertEqual(acc["codex"]["activity"]["runningFg"], 0)
        self.assertEqual(acc["codex"]["activity"]["runningDetails"], [])

    def test_running_details_aggregate_and_sort_deterministically(self):
        raws = [raw_account("codex", 5, T0)]
        snap = {
            "agents": [
                {"provider": "codex/gpt-6.1-sol", "thinking": "medium", "status": "running", "background": True, "workspaceId": "w"},
                {"provider": "codex/gpt-6.1-sol", "thinking": "medium", "status": "running", "background": True, "workspaceId": "w"},
                {"provider": "codex/gpt-6-luna", "thinking": "max", "status": "running", "background": True, "workspaceId": "w"},
                {"provider": "codex/gpt-6.1-terra", "thinking": "high", "status": "running", "background": False, "workspaceId": "w"},
            ],
            "workspaces": [{"workspaceId": "w", "background": False}],
        }
        _, acc = self.run_at(raws, T0 + 30, agents=snap)
        self.assertEqual(acc["codex"]["activity"]["running"], 3)
        self.assertEqual(acc["codex"]["activity"]["runningFg"], 1)
        self.assertEqual(acc["codex"]["activity"]["runningDetails"], [
            {"kind": "fg", "count": 1, "model": "gpt-6.1-terra", "thinking": "high"},
            {"kind": "bg", "count": 2, "model": "gpt-6.1-sol", "thinking": "medium"},
            {"kind": "bg", "count": 1, "model": "gpt-6-luna", "thinking": "max"},
        ])

    def test_ambiguous_multi_pool_and_listing_failure_are_unavailable(self):
        raws = [raw_account("claude", 10, T0, rid="claude:a"), raw_account("claude", 20, T0, rid="claude:b"),
                raw_account("codex", 5, T0)]
        _, acc = self.run_at(raws, T0 + 30)
        self.assertIsNone(acc["claude"]["activity"]["running"])
        self.assertIsNone(acc["claude"]["activity"]["runningFg"])
        self.assertIsNone(acc["claude"]["activity"]["runningDetails"])
        self.assertIsNone(acc["claude#2"]["activity"]["running"])
        self.assertIsNone(acc["claude#2"]["activity"]["runningFg"])
        self.assertIsNone(acc["claude#2"]["activity"]["runningDetails"])
        self.assertEqual(acc["codex"]["activity"]["running"], 0)
        self.assertEqual(acc["codex"]["activity"]["runningFg"], 0)
        self.assertEqual(acc["codex"]["activity"]["runningDetails"], [])
        _, acc = self.run_at([raw_account("codex", 5, T0)], T0 + 200, agents=None)
        self.assertIsNone(acc["codex"]["activity"]["running"])
        self.assertIsNone(acc["codex"]["activity"]["runningFg"])
        self.assertIsNone(acc["codex"]["activity"]["runningDetails"])

    def test_running_fg_counted_and_unknown_metadata_is_unavailable(self):
        raws = [raw_account("claude", 10, T0), raw_account("codex", 5, T0)]
        fg_only = {"agents": [{"provider": "claude", "status": "running", "background": False,
                               "backgroundWork": True, "workspaceId": "w"}],
                   "workspaces": [{"workspaceId": "w", "background": False}]}
        cases = {
            "fg": (fg_only, 0, 1),
            "missing agent flag": ({"agents": [{"provider": "claude", "status": "running", "workspaceId": "w"}],
                                    "workspaces": fg_only["workspaces"]}, None, None),
            "unlisted workspace": ({"agents": [{"provider": "claude", "status": "running", "background": False,
                                                "workspaceId": "gone"}], "workspaces": fg_only["workspaces"]}, None, None),
            "no workspace id": ({"agents": [{"provider": "claude", "status": "running", "background": False}],
                                 "workspaces": []}, None, None),
            "non-bool ws flag": ({"agents": fg_only["agents"],
                                  "workspaces": [{"workspaceId": "w", "background": "yes"}]}, None, None),
            "missing workspaces": ({"agents": fg_only["agents"]}, None, None),
        }
        for i, (name, (snap, want_bg, want_fg)) in enumerate(cases.items()):
            with self.subTest(name):
                _, acc = self.run_at(raws, T0 + 120 * i, agents=snap)
                self.assertEqual(acc["claude"]["activity"]["running"], want_bg)
                self.assertEqual(acc["claude"]["activity"]["runningFg"], want_fg)
                if name != "missing workspaces":
                    self.assertEqual(acc["codex"]["activity"]["running"], 0)
                    self.assertEqual(acc["codex"]["activity"]["runningFg"], 0)

    def test_running_count_not_live_after_missed_polls(self):
        raws = [raw_account("claude", 10, T0)]
        _, acc = self.run_at(raws, T0)
        self.assertEqual(acc["claude"]["activity"]["running"], 2)
        self.assertEqual(acc["claude"]["activity"]["runningFg"], 1)
        self.assertEqual(len(acc["claude"]["activity"]["runningDetails"]), 3)
        _, acc = self.run_at(raws, T0 + 150, agents=None)   # listing fails, last sample 150s old
        self.assertIsNone(acc["claude"]["activity"]["running"])
        self.assertIsNone(acc["claude"]["activity"]["runningFg"])
        self.assertIsNone(acc["claude"]["activity"]["runningDetails"])

    def test_legacy_running_cache_without_fg_or_details_resamples(self):
        raws = [raw_account("claude", 10, T0)]
        for old_running in (
            {"at": T0, "counts": {"claude": 0}},
            {"at": T0, "counts": {"claude": 0}, "fgCounts": {"claude": 0}},
        ):
            with self.subTest(keys=sorted(old_running)):
                with open(self.cfg["activityStateFile"], "w") as f:
                    json.dump({"v": collect.ACTIVITY_VERSION, "running": old_running}, f)
                calls = []
                accts = collect.sanitize(raws)
                collect.collect_activity(dict(self.cfg, activitySampleSeconds=60), "paseo", raws, accts, T0 + 10,
                                         agents_fn=lambda _b: calls.append(1) or AGENTS)
                self.assertEqual(len(calls), 1)
                self.assertEqual(accts[0]["activity"]["running"], 2)
                self.assertEqual(accts[0]["activity"]["runningFg"], 1)
                self.assertEqual(len(accts[0]["activity"]["runningDetails"]), 3)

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
        self.assertEqual(r["confidence"], "precise")
        self.assertEqual((r["fiveHourId"], r["weeklyId"]), ("five_hour", "weekly"))
        self.assertAlmostEqual(r["slotPct"], 20.0)
        self.assertLess(r["slotLow"], 20.0)
        self.assertGreater(r["slotHigh"], 20.0)
        self.assertLessEqual((r["slotHigh"] - r["slotLow"]) / r["slotPct"], collect.MAX_REL_SPREAD)
        self.assertEqual(r["slot"]["basis"], "measured")
        self.assertEqual(r["slot"]["openedPct"], 20)

    def test_preliminary_one_turn_estimate_and_gradual_tightening_to_precise(self):
        # Representative one-turn 20pp vs 2pp integer comparison -> preliminary ~5-16pp bound
        r1 = self.feed([(0, 20), (20, 22)], fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(r1["confidence"], "preliminary")
        self.assertAlmostEqual(r1["slotPct"], 10.0)
        self.assertAlmostEqual(r1["slotLow"], 100 / 21, places=2)      # ~4.76 -> ~5pp
        self.assertAlmostEqual(r1["slotHigh"], 300 / 19, places=2)     # ~15.79 -> ~16pp
        self.assertEqual(round(r1["slotLow"]), 5)
        self.assertEqual(round(r1["slotHigh"]), 16)
        self.assertEqual(r1["slot"]["basis"], "measured")
        self.assertEqual(r1["slot"]["openedPct"], 20)
        # More evidence in the same segment narrows bounds while still preliminary
        r2 = self.feed([(60, 26)], start=T0 + 1800, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(r2["confidence"], "preliminary")
        self.assertLess(r2["slotHigh"] - r2["slotLow"], r1["slotHigh"] - r1["slotLow"])
        # Continuing evidence in the segment crosses the precise gate (DF >= 50, spread <= 25%)
        r3 = self.feed([(90, 29)], start=T0 + 3600, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)
        self.assertEqual(r3["status"], "ok")
        self.assertEqual(r3["confidence"], "precise")
        self.assertLess(r3["slotHigh"] - r3["slotLow"], r2["slotHigh"] - r2["slotLow"])
        self.assertLessEqual((r3["slotHigh"] - r3["slotLow"]) / r3["slotPct"], collect.MAX_REL_SPREAD)

    def test_no_hardcoded_ratio_and_derived_opening(self):
        # 3:1 ratio over two 5h windows of the same week; the current window opened at f=30.
        wr = T0 + 5 * 86400
        self.feed([(f, 10 + f * 3 // 10) for f in range(0, 51, 10)], fr=T0 + 4 * 3600, wr=wr)
        start = T0 + 6 * 3600
        r = self.feed([(30 + f, 40 + (30 + f) * 3 // 10) for f in range(0, 41, 10)],
                      start=start, fr=start + 3 * 3600, wr=wr)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["confidence"], "precise")
        self.assertAlmostEqual(r["slotPct"], 30.0, delta=1.5)
        self.assertEqual(r["slot"]["basis"], "derived")
        self.assertAlmostEqual(r["slot"]["openedPct"], 49 - 30 * r["slotPct"] / 100, places=3)
        self.assertLessEqual(r["slot"]["openedLow"], r["slot"]["openedPct"])
        self.assertLessEqual(r["slot"]["openedPct"], r["slot"]["openedHigh"])

    def test_non_informative_zero_denominator_or_zero_weekly_movement_is_insufficient(self):
        # Zero denominator (5h didn't move)
        self.assertEqual(self.feed([(10, 20), (10, 25)], src="claude")["status"], "insufficient")
        # Zero weekly movement
        self.assertEqual(self.feed([(0, 20), (50, 20)], src="codex")["status"], "insufficient")
        # 1pp integer weekly move is indistinguishable from 0 after +-0.5pp rounding at both ends
        r = self.feed([(23, 2), (25, 3)], src="cursor")
        self.assertEqual(r["status"], "weak")
        self.assertEqual(r["confidence"], "preliminary")
        self.assertEqual((r["slotLow"], r["slotPct"], r["slotHigh"]), (0, 50, 100))
        self.assertNotIn("slot", r)
        # 60pp of 5h with 2pp weekly movement on a fresh pool is informative (lower bound > 0) as preliminary
        r = self.feed([(0, 20), (30, 21), (60, 22)], src="grok")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["confidence"], "preliminary")
        self.assertGreater(r["slotLow"], 0)

    def test_continuous_weekly_probe_chains_light_segments_and_guards_gaps(self):
        # Two light 1pp-weekly turns in the same week (actual Claude pattern) telescope QW to 1.0
        wr = T0 + 6 * 86400
        r1 = self.feed([(23, 2), (25, 3)], start=T0, fr=T0 + 4 * 3600, wr=wr, src="claude", plan="Pro")
        self.assertEqual(r1["status"], "weak")
        t2 = T0 + 18 * 3600
        r2 = self.feed([(3, 3), (14, 4)], start=t2, fr=t2 + 5 * 3600, wr=wr, src="claude", plan="Pro")
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(r2["confidence"], "preliminary")
        self.assertGreater(r2["slotLow"], 0)
        self.assertAlmostEqual(r2["slotPct"], 12.5, delta=0.1)  # DW=2 / DF=(2 + 14)
        # If an unobserved weekly jump occurred between segments (w=4 -> w=7), continuity breaks
        t3 = T0 + 30 * 3600
        r3 = self.feed([(0, 7), (10, 8)], start=t3, fr=t3 + 5 * 3600, wr=wr, src="claude", plan="Pro")
        # Probe 1 (DF=16, DW=2, QW=1) + isolated seg 3 (DF=10, DW=1, QW=1) -> DW=3, QW=2 -> lo > 0
        self.assertEqual(r3["status"], "ok")

    def test_antigravity_float_jitter_tolerated_and_idle_slides_do_not_evict(self):
        gem_fr, gem_wr = T0 + 4 * 3600, T0 + 5 * 86400
        tp_wr = T0 + 6 * 86400
        # Real AGY-like float32 jitter (-0.00001pp on weekly while 5h advances) must not poison segment
        samples = [
            (1.0066688, 9.3801260),
            (6.0066640, 10.3801250),
            (6.0066630, 10.3801150),  # tiny float jitter dip
            (15.870869, 12.6440108),
        ]
        acc = None
        for i, (f, w) in enumerate(samples):
            t = T0 + i * 600
            raw = raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=gem_fr, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t + 5)
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")
        self.assertGreater(rulers["gemini-weekly"]["slotLow"], 0)
        # Sliding resetsAt while 5h=0% idle must update one idle anchor, never evict the real segment
        for i in range(collect.MAX_SEGMENTS + 15):
            t = T0 + 5 * 3600 + i * 300
            raw = raw_antigravity(t, gem_5h=0, gem_wk=12.6440108, gem_fr=t + 5 * 3600, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=29.78, tp_fr=None, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t + 5)
        state = json.loads(read(self.cfg["activityStateFile"]))
        gem_segs = [v["segs"] for k, v in state["pairs"].items() if "gemini-5h" in k][0]
        self.assertEqual(len(gem_segs), 2)  # 1 real segment + 1 coalesced idle anchor
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")

    def test_antigravity_weekly_downward_correction_preserves_ruler_and_widens_bounds(self):
        gem_fr, gem_wr = T0 + 4 * 3600, T0 + 5 * 86400
        tp_wr = T0 + 6 * 86400
        # Observed AGY Gemini sequence: weekly dropped -0.597pp (> DROP_TOLERANCE_PP) while 5h rose.
        samples = [
            (34.63415503501892, 17.58483052253723),
            (53.99138033390045, 22.674137353897095),
            (54.74175214767456, 22.07689881324768),
        ]
        acc = None
        for i, (f, w) in enumerate(samples):
            t = T0 + i * 900
            raw = raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=gem_fr, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=79.78, tp_fr=None, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t + 5)
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        gem = rulers["gemini-weekly"]
        self.assertEqual(gem["status"], "ok")
        self.assertGreater(gem["slotLow"], 0)
        # Widened bounds keep the true ~25% ratio inside [slotLow, slotHigh].
        self.assertLess(gem["slotLow"], 25.0)
        self.assertGreater(gem["slotHigh"], 25.0)
        self.assertIn("slot", gem)
        state = json.loads(read(self.cfg["activityStateFile"]))
        seg = [v["segs"][-1] for k, v in state["pairs"].items() if "gemini-5h" in k][0]
        self.assertFalse(seg.get("bad"))
        self.assertAlmostEqual(seg["b"][2], 22.07689881324768, places=6)
        self.assertAlmostEqual(seg["wd"], 22.674137353897095 - 22.07689881324768, places=6)
        # A subsequent clean 25%/slot segment in the same week remains consistent, not rejected.
        t2 = T0 + 6 * 3600
        gem_fr2 = t2 + 5 * 3600
        for i, (f, w) in enumerate([(0.0, 22.07689881324768), (40.0, 32.07689881324768)]):
            raw = raw_antigravity(t2 + i * 600, gem_5h=f, gem_wk=w, gem_fr=gem_fr2, gem_wr=gem_wr,
                                  tp_5h=0, tp_wk=79.78, tp_fr=None, tp_wr=tp_wr)
            _, acc = self.run_at([raw], t2 + i * 600 + 5)
        gem2 = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}["gemini-weekly"]
        self.assertEqual(gem2["status"], "ok")
        self.assertAlmostEqual(gem2["slotPct"], 24.1, delta=1.5)

    def test_weekly_drop_below_segment_start_is_bad_and_huge_drop_degrades_to_weak(self):
        # Weekly drop below segment start (a.w - tol) is a genuine reset/anomaly -> bad.
        self.feed([(0, 20), (30, 25)], src="codex")
        r = self.feed([(35, 18)], start=T0 + 1800, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400, src="codex")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["confidence"], "preliminary")
        self.assertNotIn("slot", r)
        state = json.loads(read(self.cfg["activityStateFile"]))
        self.assertTrue(list(state["pairs"].values())[0]["segs"][-1].get("bad"))
        # Huge weekly drop staying above segment start widens qw >= dw -> degrades to weak (no ticks).
        r_weak = self.feed([(0, 20), (50, 40), (60, 25)], src="grok")
        self.assertEqual(r_weak["status"], "weak")
        self.assertNotIn("slot", r_weak)

    def test_reset_inside_identity_and_changed_reset_start_new_segments(self):
        self.feed([(0, 20), (30, 23), (60, 26)])
        # usage drop under the same reset identity: freeze the accepted prefix
        r = self.feed([(10, 26)], start=T0 + 7200, fr=T0 + 4 * 3600, wr=T0 + 5 * 86400)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["confidence"], "preliminary")
        self.assertNotIn("slot", r)
        state = json.loads(read(self.cfg["activityStateFile"]))
        segs = list(state["pairs"].values())[0]["segs"]
        self.assertTrue(segs[-1].get("bad"))
        self.assertEqual(segs[-1]["b"][1:], [60, 26])
        self.assertEqual(segs[-1]["rejected"]["point"], [T0 + 7200, 10, 26])
        self.assertTrue(segs[-1]["rejected"]["fiveDrop"])
        self.assertNotIn("rejected", r)
        self.assertEqual(r["slotPct"], 10)
        # Legacy archives lack failure metadata but froze the same endpoints.
        del segs[-1]["rejected"]
        self.assertEqual(collect.estimate_ratio(segs, "plus")[0][-1], "preliminary")
        # a different 5h reset is a new segment, never stitched onto the old one
        r = self.feed([(0, 26), (30, 29)], start=T0 + 5 * 3600, fr=T0 + 9 * 3600, wr=T0 + 5 * 86400)
        segs = list(json.loads(read(self.cfg["activityStateFile"]))["pairs"].values())[0]["segs"]
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[-1]["a"][1:], [0, 26])
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["confidence"], "preliminary")

    def test_gemini_frozen_prefix_idle_and_clean_recovery(self):
        wr = T0 + 5 * 86400
        def sample(offset, f, w, reset):
            t = T0 + offset
            raw = raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=T0 + reset, gem_wr=wr)
            _, acc = self.run_at([raw], t + 5)
            return next(r for r in acc["antigravity"]["activity"]["rulers"]
                        if r["weeklyId"] == "gemini-weekly")

        sample(0, 5, 10, 14400)
        sample(600, 85, 26, 14400)
        sample(900, 30, 26, 14400)
        idle = sample(18000, 0, 26, 36000)
        self.assertEqual(idle["slotPct"], 20)
        self.assertEqual(idle["confidence"], "preliminary")
        self.assertNotIn("slot", idle)
        self.assertEqual(sample(18600, 5, 27, 36000)["slotPct"], 20)
        clean = sample(19200, 80, 50, 36000)
        self.assertEqual(clean["slotPct"], 30)
        self.assertEqual(clean["confidence"], "precise")
        self.assertIn("slot", clean)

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

    def test_moderate_float_segment_variance_degrades_to_preliminary_and_rejects_large_divergence(self):
        wr = T0 + 5 * 86400
        # Segment 1 (float AGY Gemini-like): 22.4%p/5h over 33.45pp
        t = T0
        fr1 = t + 4 * 3600
        for f, w in ((2.934, 38.044), (36.382, 45.540)):
            _, acc = self.run_at([raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=fr1, gem_wr=wr)], t + 5)
            t += 1800
        # Segment 2: 28.5%p/5h over 25pp (DF total > 50, ratio 1.27x <= 1.5x -> preliminary empirical band, never precise)
        t = T0 + 6 * 3600
        fr2 = t + 4 * 3600
        for f, w in ((0.0, 45.479), (25.001, 52.597)):
            _, acc = self.run_at([raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=fr2, gem_wr=wr)], t + 5)
            t += 1800
        gem = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}["gemini-weekly"]
        self.assertEqual(gem["status"], "ok")
        self.assertEqual(gem["confidence"], "preliminary")
        self.assertGreater(gem["slotPct"], 24.0)
        self.assertLess(gem["slotPct"], 26.0)
        self.assertLessEqual(gem["slotLow"], 22.5)
        self.assertGreaterEqual(gem["slotHigh"], 28.4)
        self.assertIn("slot", gem)

        # Segment 3: 2x jump (45%p/5h vs 22.4%p/5h -> > 1.5x) still fails closed as inconsistent
        t = T0 + 12 * 3600
        fr3 = t + 4 * 3600
        for f, w in ((0.0, 55.0), (20.123, 64.055)):
            _, acc = self.run_at([raw_antigravity(t, gem_5h=f, gem_wk=w, gem_fr=fr3, gem_wr=wr)], t + 5)
            t += 1800
        gem2 = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}["gemini-weekly"]
        self.assertEqual(gem2["status"], "inconsistent")

        # Zero-weekly segment contradicting positive segment also stays inconsistent
        est, status = collect._estimate_parts(
            [(30.0, 7.5, 1e-6, 1e-6), (20.0, 0.0, 1e-6, 1e-6)],
            [(30.0, 7.5, 1e-6, 1e-6), (20.0, 0.0, 1e-6, 1e-6)],
        )
        self.assertIsNone(est)
        self.assertEqual(status, "inconsistent")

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

    def test_idle_history_without_short_clock_then_resume(self):
        wr = T0 + 5 * 86400
        active = self.feed([(0, 20), (50, 30)], src="claude", wr=wr)
        t = T0 + 18000
        before = json.loads(read(self.cfg["activityStateFile"]))["pairs"]
        for f, fr, weekly, plan, status in [
                (0, None, wr, "plus", "ok"), (1, None, wr, "plus", "unavailable"),
                (0, None, t - 1, "plus", "unavailable"), (0, None, wr, "pro", "insufficient")]:
            _, acc = self.run_at([raw_pair("claude", f, 30, t, fr, weekly, plan)], t + 5)
            r = acc["claude"]["activity"]["ruler"]
            self.assertEqual(r["status"], status)
            self.assertNotIn("slot", r)
            if status == "ok":
                self.assertEqual(r["slotPct"], active["slotPct"])
        self.assertEqual(json.loads(read(self.cfg["activityStateFile"]))["pairs"], before)
        resumed = self.feed([(5, 31)], start=t + 600, src="claude", wr=wr)
        self.assertEqual(resumed["slotPct"], active["slotPct"])
        self.assertIn("slot", resumed)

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
        # Phase 1: Gemini active (20pp/slot), 3p unused (resetsAt=None) -> Gemini measures, 3p lacks history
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
        self.assertEqual(rulers["3p-weekly"], {"status": "insufficient", "fiveHourId": "3p-5h", "weeklyId": "3p-weekly"})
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
        # Phase 3: Only the 3p active slot is lost on a drop
        t_bad = T0 + 8400
        raw = raw_antigravity(t_bad, gem_5h=65.125, gem_wk=15.25, gem_fr=gem_fr, gem_wr=gem_wr,
                              tp_5h=10.0, tp_wk=35.75, tp_fr=tp_fr, tp_wr=tp_wr)
        _, acc = self.run_at([raw], t_bad + 5)
        rulers = {r["weeklyId"]: r for r in acc["antigravity"]["activity"]["rulers"]}
        self.assertEqual(rulers["gemini-weekly"]["status"], "ok")
        self.assertEqual(rulers["3p-weekly"]["status"], "ok")
        self.assertNotIn("slot", rulers["3p-weekly"])
        self.assertEqual(rulers["3p-weekly"]["confidence"], "preliminary")
        self.assertAlmostEqual(rulers["3p-weekly"]["slotPct"], 10)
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
        self.assertEqual(set(acc["claude"]["activity"]), {"running", "runningFg", "runningDetails", "ruler"})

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
    print(json.dumps([{"id": "x", "provider": "claude/claude-opus-5-5", "thinking": "high", "status": "running", "background": True, "workspaceId": "w"}]))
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
                   "lastKnownFile": os.path.join(d, "last_known.json"),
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
                    self.assertEqual(doc["accounts"][0]["activity"]["runningFg"], 0)
                    self.assertEqual(doc["accounts"][0]["activity"]["runningDetails"], [
                        {"kind": "bg", "count": 1, "model": "claude-opus-5-5", "thinking": "high"},
                    ])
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
function element(tag) {
  return {tag, children: [], style: {}, className: "", hidden: false, attrs: {},
    classList: {add() {}},
    append(...n) { this.children.push(...n); }, replaceChildren() { this.children = []; },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; }};
}
const elements = new Map();
const document = {documentElement: {}, createElement: element, addEventListener() {},
  querySelectorAll() { return nodes(elements.get("app")).filter(n => n.attrs && n.attrs["aria-controls"] && n.attrs["aria-expanded"] === "true"); },
  getElementById(id) {
    if (elements.has("app") && (id.startsWith("act-detail-") || id.startsWith("act-run-detail-"))) return nodes(elements.get("app")).find(n => n.id === id);
    if (!elements.has(id)) elements.set(id, element()); return elements.get(id);
  }};
const _now = Date.now();
const _iso = ms => new Date(ms).toISOString();
"""

DOC = """
const H = 3600000;
const five = (used, resetIn) => ({id: "five_hour", label: "Session", usedPct: used, remainingPct: 100 - used,
  resetsAt: resetIn == null ? null : _iso(_now + resetIn), durationSeconds: 18000});
const weekly = used => ({id: "weekly", label: "Weekly", usedPct: used, remainingPct: 100 - used,
  resetsAt: _iso(_now + 50 * H), durationSeconds: 604800});
const ruler = {status: "ok", confidence: "precise", fiveHourId: "five_hour", weeklyId: "weekly",
  slotPct: 10, slotLow: 9.6, slotHigh: 10.4,
  slot: {openedPct: 27, openedLow: 26.5, openedHigh: 27.5, basis: "measured"}};
const prelimRuler = {status: "ok", confidence: "preliminary", fiveHourId: "five_hour", weeklyId: "weekly",
  slotPct: 10, slotLow: 4.762, slotHigh: 15.789,
  slot: {openedPct: 20, openedLow: 19.42, openedHigh: 20.5, basis: "measured"}};
// 5h window started 2h ago (3h left): 40% elapsed.
const acct = {key: "claude", source: "claude", name: "Claude", status: "available", successfulAt: _iso(_now - 120000),
  activity: {running: 2, runningFg: 1, runningDetails: [
    {kind: "fg", count: 1, model: "claude-opus-5-5", thinking: "high"},
    {kind: "bg", count: 2, model: "claude-sonnet-5-5", thinking: "medium"},
  ], ruler}, windows: [five(30, 3 * H), weekly(30)]};
// Reversed provider order (observed live AGY payload): gemini-weekly, gemini-5h, 3p-weekly, 3p-5h
const ag = {key: "antigravity", source: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 0, runningFg: 0, rulers: [
    {status: "ok", confidence: "precise", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly",
     slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
     slot: {openedPct: 12, openedLow: 11.5, openedHigh: 12.5, basis: "measured"}},
    {status: "unavailable", fiveHourId: "3p-5h", weeklyId: "3p-weekly"},
  ]},
  windows: [{...weekly(16), id: "gemini-weekly", label: "Gemini · Weekly"},
            {...five(20, 1 * H), id: "gemini-5h", label: "Gemini · 5h"},
            {...weekly(30), id: "3p-weekly", label: "Claude and GPT · Weekly"},
            {...five(0, null), id: "3p-5h", label: "Claude and GPT · 5h"}]};
const agBoth = {key: "antigravity", source: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 1, rulers: [
    {status: "ok", confidence: "precise", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly",
     slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
     slot: {openedPct: 10, openedLow: 9.5, openedHigh: 10.5, basis: "measured"}},
    {status: "ok", confidence: "preliminary", fiveHourId: "3p-5h", weeklyId: "3p-weekly",
     slotPct: 10, slotLow: 4.762, slotHigh: 15.789,
     slot: {openedPct: 30, openedLow: 29.4, openedHigh: 30.5, basis: "measured"}},
  ]},
  windows: [{...weekly(15), id: "gemini-weekly"}, {...five(25, 2 * H), id: "gemini-5h"},
            {...weekly(35), id: "3p-weekly"}, {...five(50, 3 * H), id: "3p-5h"}]};
const agPartialUnknown = {key: "antigravity", source: "antigravity", name: "Antigravity", status: "available",
  successfulAt: _iso(_now), activity: {running: 0, ruler: {status: "ambiguous"}},
  windows: [{id: "extra-top", label: "Extra Top", usedPct: 5, remainingPct: 95, durationSeconds: 86400},
            {...weekly(30), id: "3p-weekly", label: "Claude and GPT · Weekly"},
            {id: "extra-mid", label: "Extra Mid", usedPct: 15, remainingPct: 85, durationSeconds: 86400},
            {...weekly(16), id: "gemini-weekly", label: "Gemini · Weekly"},
            {...five(20, 1 * H), id: "gemini-5h", label: "Gemini · 5h"},
            {id: "extra-bot", label: "Extra Bot", usedPct: 25, remainingPct: 75, durationSeconds: 86400}]};
const nonAgyReversed = {key: "other", source: "other", name: "Other", status: "available", successfulAt: _iso(_now),
  windows: [{...weekly(16), id: "gemini-weekly"}, {...five(20, 1 * H), id: "gemini-5h"},
            {...weekly(30), id: "3p-weekly"}, {...five(0, null), id: "3p-5h"}]};
const dupRuler = {key: "antigravity", source: "antigravity", name: "Antigravity", status: "available", successfulAt: _iso(_now),
  activity: {running: 0, rulers: [
    {status: "ok", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly", slotPct: 20, slotLow: 19.2, slotHigh: 20.8},
    {status: "ok", fiveHourId: "3p-5h", weeklyId: "gemini-weekly", slotPct: 10, slotLow: 9.6, slotHigh: 10.4},
  ]},
  windows: [{...five(20, 1 * H), id: "gemini-5h"}, {...weekly(16), id: "gemini-weekly"}]};
const meta = (t = _now) => ({version: 2, sampledAt: _iso(t)});
const docs = {
  fresh: {generatedAt: _iso(_now), activity: meta(_now - 60000),
          accounts: [acct, {key: "codex", source: "codex", name: "Codex", status: "available", successfulAt: _iso(_now),
                            activity: {running: 0, runningFg: 0, ruler: {status: "insufficient"}},
                            windows: [five(10, 4 * H), weekly(20)]}, ag]},
  bgOnlyLegacy: {generatedAt: _iso(_now), activity: meta(_now - 60000),
                 accounts: [{...acct, activity: {running: 2, ruler}}]},
  partialRunning: {generatedAt: _iso(_now), activity: meta(_now - 60000),
                   accounts: [{...acct, activity: {running: 2, runningFg: null, ruler}}]},
  badRunningDetails: {generatedAt: _iso(_now), activity: meta(_now - 60000),
                      accounts: [{...acct, activity: {running: 2, runningFg: 1, runningDetails: [
                        {kind: "fg", count: 1, model: "claude-opus-5-5", thinking: "high"},
                      ], ruler}}]},
  unknownModelRun: {generatedAt: _iso(_now), activity: meta(_now - 60000),
                    accounts: [{...acct, activity: {running: 0, runningFg: 1, runningDetails: [
                      {kind: "fg", count: 1},
                    ], ruler}}]},
  mergedModelRun: {generatedAt: _iso(_now), activity: meta(_now - 60000),
                   accounts: [{...acct, activity: {running: 3, runningFg: 2, runningDetails: [
                     {kind: "fg", count: 1, model: "claude-opus-5-5", thinking: "high"},
                     {kind: "bg", count: 2, model: "claude-opus-5-5", thinking: "high"},
                     {kind: "fg", count: 1, model: "claude-sonnet-5-5", thinking: "medium"},
                     {kind: "bg", count: 1, model: "claude-sonnet-5-5", thinking: "high"},
                   ], ruler}}]},
  prelim: {generatedAt: _iso(_now), activity: meta(_now - 60000),
           accounts: [{...acct, windows: [five(20, 3 * H), weekly(22)], activity: {running: 1, ruler: prelimRuler}}]},
  weak: {generatedAt: _iso(_now), activity: meta(_now - 60000),
         accounts: [{...acct, activity: {running: 0,
           ruler: {...prelimRuler, status: "weak", slotLow: 0, slotPct: 50, slotHigh: 100}}}]},
  agBoth: {generatedAt: _iso(_now), activity: meta(_now - 60000), accounts: [agBoth]},
  agOrder: {generatedAt: _iso(_now), activity: meta(_now - 60000), accounts: [ag, agPartialUnknown, nonAgyReversed]},
  dupRuler: {generatedAt: _iso(_now), activity: meta(_now - 60000), accounts: [dupRuler]},
  stale: {generatedAt: _iso(_now), activity: meta(_now - 200000), accounts: [acct]},
  future: {generatedAt: _iso(_now), activity: meta(_now + 600000),
          accounts: [{...acct, successfulAt: _iso(_now + 600000)}]},
  staleSnapshot: {generatedAt: _iso(_now - 3600000), activity: meta(), accounts: [{...acct, successfulAt: _iso(_now - 3600000)}]},
  oldObs: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, successfulAt: _iso(_now - 1300000)}]},
  twelveMinObs: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, successfulAt: _iso(_now - 720000)}]},
  unavailable: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, status: "error"}]},
  fiveReset: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, windows: [five(30, -60000), weekly(30)]}]},
  noSlot: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, slot: undefined}}}]},
  contradict: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, slot: {openedPct: 5, openedLow: 4.5, openedHigh: 5.5, basis: "derived"}}}}]},
  wide: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {...ruler, confidence: "preliminary", slotLow: 6, slotHigh: 14, slot: undefined}}}]},
  edge: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, windows: [five(30, 3 * H), weekly(96)],
          activity: {running: 1, ruler: {...ruler, slot: {openedPct: 95, openedLow: 94.5, openedHigh: 95.5,
          basis: "measured"}}}}]},
  limitedEarly: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct,
          windows: [five(30, 3 * H), {...weekly(96), resetsAt: _iso(_now + H)}],
          activity: {running: 1, ruler: {...prelimRuler, slot: undefined}}}]},
  idleLimited: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct,
          successfulAt: _iso(_now - 3600000),
          windows: [five(0, null), weekly(96)],
          activity: {running: 0, ruler: {...ruler, slot: undefined}}}]},
  v2NoConf: {generatedAt: _iso(_now), activity: meta(), accounts: [{...acct, activity: {running: 1,
          ruler: {status: "ok", fiveHourId: "five_hour", weeklyId: "weekly", slotPct: 10, slotLow: 9.6, slotHigh: 10.4}}}]},
  v1: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now), deltaMinutes: 15},
          accounts: [{...acct, activity: {running: 1, windows: [{id: "five_hour", delta15m: 3.25, status: "ok"}]}}]},
  legacy: {generatedAt: _iso(_now), accounts: [{key: "claude", source: "claude", name: "Claude", status: "available",
          windows: [five(20, 1 * H)]}]},
};
const flatVisible = n => n.hidden ? "" : [n.textContent ?? "", ...(n.children || []).map(flatVisible)].join("|");
const flatAll = n => [n.textContent ?? "", ...(n.children || []).map(flatAll)].join("|");
const nodes = (n, acc = []) => { acc.push(n); (n.children || []).forEach(c => nodes(c, acc)); return acc; };
const shapes = () => nodes(elements.get("app")).filter(n => /\\b(cut|pace|slot|slot-pace|stripe)\\b/.test(n.className))
  .map(n => n.className + "@" + n.style.left + (n.style.width ? "+" + n.style.width : ""));
const rowIds = card => nodes(card).filter(n => n.attrs && n.attrs["data-window-id"]).map(n => n.attrs["data-window-id"]);
const rowPairs = card => nodes(card).filter(n => n.attrs && n.attrs["data-window-id"]).map(n => {
  const lbl = nodes(n).find(c => c.className === "row-label");
  const pct = nodes(n).find(c => c.className === "row-pct");
  return [n.attrs["data-window-id"], lbl ? lbl.textContent : "", pct ? pct.textContent : ""];
});
const out = {};
for (const [k, d] of Object.entries(docs)) {
  openPools.clear();
  render(d);
  const cards = elements.get("app").children;
  const closed = cards.map(flatVisible);
  const runToggles = cards.map(card => nodes(card).find(n => /\\bact-chip-btn\\b/.test(n.className)) || null);
  const runDetailsOpened = runToggles.map((btn, i) => {
    if (!btn) return null;
    btn.onclick();
    const pop = nodes(cards[i]).find(n => n.id === btn.attrs["aria-controls"] && !n.hidden);
    const lines = pop ? (pop.children || []).map(c => {
      if (/\\bact-run-row\\b/.test(c.className)) {
        const model = nodes(c).find(x => x.className === "act-run-model")?.textContent || "";
        const think = nodes(c).find(x => x.className === "act-run-think")?.textContent || "";
        const counts = nodes(c).find(x => x.className === "act-run-counts")?.textContent || "";
        return [model, think, counts].filter(Boolean).join(" | ");
      }
      return c.textContent;
    }) : null;
    btn.onclick();
    return {lines, closedAfterSecondClick: Boolean(pop && pop.hidden), label: btn.attrs["aria-label"]};
  });
  const toggles = nodes(elements.get("app")).filter(n => n.className === "pool-hit");
  const toggleInfo = toggles.map(b => ({text: b.textContent, cls: b.className, expanded: b.attrs["aria-expanded"], label: b.attrs["aria-label"]}));
  const snapshots = cards.map(() => new Set());
  const byRow = cards.map(() => ({}));
  toggles.forEach(b => {
    b.onclick();
    cards.forEach((card, i) => nodes(card).filter(n => n.attrs && n.attrs["data-window-id"]).forEach(row => {
      const pop = nodes(row).find(n => n.className === "act-detail" && !n.hidden);
      if (pop) {
        snapshots[i].add(flatVisible(pop));
        byRow[i][row.attrs["data-window-id"]] = (pop.children || []).map(c => c.textContent);
      }
    }));
  });
  const opened = snapshots.map((s, i) => closed[i] + [...s].join(""));
  const afterToggleExpanded = toggles.map(b => b.attrs["aria-expanded"]);
  out[k] = {
    closed, opened, byRow, runDetailsOpened, meta: elements.get("meta").textContent, shapes: shapes(),
    toggles: toggleInfo, afterToggleExpanded,
    rowIds: cards.map(rowIds), rowPairs: cards.map(rowPairs),
  };
}
out.btn = elements.get("modeActivity").textContent;
out.activeBtn = elements.get("modeActivity").className;
document.getElementById("modePaseo").onclick();
out.savedMode = store["paseo-usage-mode"];
openPools.clear();
render(docs.agOrder);
out.nativeOrder = {
  cards: elements.get("app").children.map(flatVisible),
  rowIds: elements.get("app").children.map(rowIds),
  rowPairs: elements.get("app").children.map(rowPairs),
  shapes: shapes(),
  toggles: nodes(elements.get("app")).filter(n => n.className === "pool-hit").length,
};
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
        joined = " ".join(out["fresh"]["closed"])
        for word in ("BG", "FG", "claude-opus-5-5", "pp", "elapsed", "full 5h", "×5h"):
            self.assertNotIn(word, joined)
        self.assertEqual(out["fresh"]["shapes"], [])
        self.assertEqual(out["fresh"]["toggles"], [])
        self.assertEqual(out["activeBtn"], "btn")
        # AGY window display order contract applies in native view too
        self.assertEqual(out["agOrder"]["rowIds"][0], ["gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"])
        self.assertEqual(out["agOrder"]["rowPairs"][0], [
            ["gemini-5h", "Gemini · 5h", "80% left"],
            ["gemini-weekly", "Gemini · Weekly", "84% left"],
            ["3p-5h", "Claude and GPT · 5h", "100% left"],
            ["3p-weekly", "Claude and GPT · Weekly", "70% left"],
        ])
        self.assertEqual(out["agOrder"]["rowIds"][1],
                         ["extra-top", "gemini-5h", "extra-mid", "gemini-weekly", "3p-weekly", "extra-bot"])
        self.assertEqual(out["agOrder"]["rowIds"][2],
                         ["gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"])

    def test_activity_mode_en(self):
        out = self.run_js("en", '"paseo-usage-mode": "activity"')
        # Default closed view is visually clean: no redundant elapsed/slot footer text
        closed_all = " ".join(out["fresh"]["closed"])
        self.assertIn("|FG 1 · BG 2|", out["fresh"]["closed"][0])
        self.assertIn("|FG 0 · BG 0|", out["fresh"]["closed"][1])
        self.assertIn("|BG 2|", out["bgOnlyLegacy"]["closed"][0])
        self.assertIn("|FG/BG —|", out["partialRunning"]["closed"][0])
        # Running model/thinking details stay hidden until the chip is clicked
        self.assertNotIn("claude-opus-5-5", closed_all)
        self.assertEqual(out["fresh"]["runDetailsOpened"][0]["lines"], [
            "claude-sonnet-5-5 | medium | BG 2",
            "claude-opus-5-5 | high | FG 1",
        ])
        self.assertTrue(out["fresh"]["runDetailsOpened"][0]["closedAfterSecondClick"])
        # Zero-running, unavailable, and mismatched/legacy chips consistently open explanatory popups
        self.assertEqual(out["fresh"]["runDetailsOpened"][1]["lines"], ["No running agents"])
        self.assertEqual(out["stale"]["runDetailsOpened"][0]["lines"], ["Running FG/BG count unavailable"])
        self.assertEqual(out["partialRunning"]["runDetailsOpened"][0]["lines"], ["Running FG/BG count unavailable"])
        self.assertEqual(out["badRunningDetails"]["runDetailsOpened"][0]["lines"], ["Running model/thinking details unavailable"])
        self.assertEqual(out["bgOnlyLegacy"]["runDetailsOpened"][0]["lines"], ["Running model/thinking details unavailable"])
        self.assertEqual(out["unknownModelRun"]["runDetailsOpened"][0]["lines"], ["unknown model | FG 1"])
        # Same (model, thinking) merges FG + BG on one row; sorted by total desc, model asc, thinking level desc
        self.assertEqual(out["mergedModelRun"]["runDetailsOpened"][0]["lines"], [
            "claude-opus-5-5 | high | FG 1 · BG 2",
            "claude-sonnet-5-5 | high | BG 1",
            "claude-sonnet-5-5 | medium | FG 1",
        ])
        # Inline weekly 5h slot balance (after consuming current active 5h): Claude (73-10)/10 = 6.3 / 10
        self.assertIn("|6.3/10 ×5h|", out["fresh"]["closed"][0])
        # Preliminary Codex: (80-10)/10 = 7 / 10 with approx prefix
        self.assertIn("|≈7/10 ×5h|", out["prelim"]["closed"][0])
        # AGY Gemini: (88-20)/20 = 3.4 / 5
        self.assertIn("|3.4/5 ×5h|", out["fresh"]["closed"][2])
        for hidden_text in ("elapsed", "full 5h", "pp weekly"):
            self.assertNotIn(hidden_text, closed_all)
        # Rows with hidden activity details can open their own popup; idle 3p-5h without a limit stays plain.
        self.assertEqual(len(out["fresh"]["toggles"]), 7)
        self.assertTrue(all(t["expanded"] == "false" for t in out["fresh"]["toggles"]))
        self.assertEqual(out["fresh"]["afterToggleExpanded"].count("true"), 1)
        # Opened details are scoped per bar without card/row duplicates or static legends
        claude_rows, codex_rows, ag_rows = out["fresh"]["byRow"]
        self.assertEqual(claude_rows["five_hour"], ["40% of 5h elapsed"])
        self.assertEqual(claude_rows["weekly"], [
            "1 full 5h ≈ 10pp weekly (9.6–10.4pp)",
            "This 5h: 3 of 10pp used",
        ])
        claude, codex, ag = out["fresh"]["opened"]
        for removed in ("30% used", "opened ", "full 5h left", "Observed", "outline", "dimmed", "15m"):
            self.assertNotIn(removed, claude)
        shapes = out["fresh"]["shapes"]
        paces = [float(x.split("@")[1].rstrip("%")) for x in shapes if x.startswith("pace@")]
        self.assertAlmostEqual(paces[0], 60, places=2)            # 100 - 40% elapsed on the remaining bar
        self.assertIn("stripe@70%+3%", shapes)                    # actual: weekly used 27 -> 30
        self.assertIn("slot@63%+10%", shapes)                     # potential full slot from opening 27
        # Projected 5h uniform-pace tick inside Claude's weekly slot: right(73) - 0.4 * 10 = 69%
        slot_paces = [float(x.split("@")[1].rstrip("%")) for x in shapes if x.startswith("slot-pace@")]
        self.assertAlmostEqual(slot_paces[0], 69, places=2)
        # Antigravity gemini-weekly: right(88) - 0.8 * 20 = 72%
        self.assertAlmostEqual(slot_paces[1], 72, places=2)
        # 12-minute-old observation stays fresh under 20m OBS_FRESH_MS
        self.assertTrue(any(s.startswith("slot@") for s in out["twelveMinObs"]["shapes"]))
        self.assertTrue(any(s.startswith("slot-pace@") for s in out["twelveMinObs"]["shapes"]))
        # claude cuts (8, excluding slot edges 63 & 73) + antigravity gemini-weekly cuts (3 at 8, 28, 48; excluding slot edges 68 & 88)
        cuts = sorted(float(x.split("@")[1].rstrip("%")) for x in shapes if x.startswith("cut@"))
        self.assertEqual(cuts, [3, 8, 13, 23, 28, 33, 43, 48, 53, 83, 93])
        # insufficient ratio: plain weekly bar, detail explains gathering evidence on weekly row only
        self.assertEqual(codex_rows["five_hour"], ["20% of 5h elapsed"])
        self.assertEqual(codex_rows["weekly"], ["Weekly ruler: gathering evidence"])
        # multi-pair antigravity: AGY order normalized, gemini-weekly shows ruler, idle 3p-5h has no popup
        self.assertEqual(out["fresh"]["rowIds"][2], ["gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"])
        self.assertEqual(ag_rows["gemini-5h"], ["80% of 5h elapsed"])
        self.assertEqual(ag_rows["gemini-weekly"], [
            "1 full 5h ≈ 20pp weekly (19.2–20.8pp)",
            "This 5h: 4 of 20pp used",
        ])
        self.assertNotIn("3p-5h", ag_rows)
        self.assertEqual(ag_rows["3p-weekly"], ["Weekly ruler: unavailable for current window"])
        self.assertEqual(ag.count("elapsed"), 1)
        self.assertIn("stripe@84%+4%", shapes)
        self.assertIn("slot@68%+20%", shapes)
        # preliminary one-turn estimate: dashed marks, weekly row carries preliminary label & compact bounds
        self.assertEqual(out["prelim"]["toggles"][0]["cls"], "pool-hit")
        self.assertNotIn("preliminary estimate", out["prelim"]["toggles"][0]["label"])
        self.assertIn("preliminary estimate", out["prelim"]["toggles"][1]["label"])
        self.assertTrue(any(s.startswith("cut prelim@") for s in out["prelim"]["shapes"]))
        self.assertTrue(any(s.startswith("slot prelim@") for s in out["prelim"]["shapes"]))
        self.assertNotIn("5–16pp", out["prelim"]["closed"][0])
        self.assertEqual(out["prelim"]["byRow"][0]["five_hour"], ["40% of 5h elapsed"])
        self.assertEqual(out["prelim"]["byRow"][0]["weekly"], [
            "Preliminary · 1 full 5h ≈ 10pp weekly (5–16pp)",
            "This 5h: 2 of 10pp used",
        ])
        self.assertNotIn("Wide range", out["prelim"]["opened"][0])
        # weekly-limited 5h shows cap/early/prelim range on 5h row only, not weekly row
        self.assertEqual(out["limitedEarly"]["byRow"][0]["five_hour"], [
            "40% of 5h elapsed",
            "Capped by weekly quota until weekly reset (25.3–70% usable)",
        ])
        self.assertEqual(out["limitedEarly"]["byRow"][0]["weekly"], [
            "Preliminary · 1 full 5h ≈ 10pp weekly (5–16pp)",
        ])
        self.assertIn("preliminary estimate", out["limitedEarly"]["toggles"][0]["label"])
        # idle weekly-limited 5h still opens its own concise cap note
        self.assertEqual(out["idleLimited"]["byRow"][0]["five_hour"], ["Capped by weekly quota"])
        self.assertEqual(out["idleLimited"]["byRow"][0]["weekly"], ["1 full 5h ≈ 10pp weekly (9.6–10.4pp)"])
        # both antigravity pairs measured independently (one precise, one preliminary)
        both_rows = out["agBoth"]["byRow"][0]
        self.assertEqual(both_rows["gemini-weekly"][0], "1 full 5h ≈ 20pp weekly (19.2–20.8pp)")
        self.assertEqual(both_rows["3p-weekly"][0], "Preliminary · 1 full 5h ≈ 10pp weekly (5–16pp)")
        self.assertIn("stripe@85%+5%", out["agBoth"]["shapes"])
        self.assertIn("slot@70%+20%", out["agBoth"]["shapes"])
        self.assertIn("stripe@65%+5%", out["agBoth"]["shapes"])
        self.assertIn("slot prelim@60%+10%", out["agBoth"]["shapes"])
        # AGY order in Activity mode and after toggling back to native Paseo mode
        self.assertEqual(out["agOrder"]["rowIds"][0], ["gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"])
        self.assertEqual(out["agOrder"]["rowIds"][1],
                         ["extra-top", "gemini-5h", "extra-mid", "gemini-weekly", "3p-weekly", "extra-bot"])
        self.assertEqual(out["agOrder"]["rowIds"][2], ["gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"])
        # malformed duplicate weeklyId in rulers is suppressed
        self.assertNotIn("full 5h", out["dupRuler"]["opened"][0])
        self.assertFalse(any(x.startswith(("cut", "slot", "stripe")) for x in out["dupRuler"]["shapes"]))
        # FG/BG counts stale after ~3 missed polls; overlays depend on the observation instead
        self.assertIn("FG/BG —", out["stale"]["closed"][0])
        self.assertIn("full 5h", out["stale"]["opened"][0])
        for case in ("future", "unavailable"):
            with self.subTest(case):
                self.assertEqual(out[case]["toggles"], [])
                self.assertEqual(out[case]["shapes"], [])
        self.assertEqual(out["staleSnapshot"]["toggles"], [])
        old = out["oldObs"]
        self.assertNotIn("five_hour", old["byRow"][0])
        self.assertEqual(old["byRow"][0]["weekly"], ["1 full 5h ≈ 10pp weekly (9.6–10.4pp)"])
        self.assertTrue(any(x.startswith("cut@") for x in old["shapes"]))
        self.assertTrue(any(x.startswith("pace@") for x in old["shapes"]))
        self.assertIn("slot@60%+10%", old["shapes"])
        self.assertFalse(any(x.startswith("stripe") for x in old["shapes"]))
        # 5h reset already passed on a stale card: no elapsed marker or consumed portion
        reset = out["fiveReset"]["byRow"][0]
        self.assertNotIn("five_hour", reset)
        self.assertEqual(reset["weekly"], ["1 full 5h ≈ 10pp weekly (9.6–10.4pp)"])
        self.assertFalse(any(x.startswith(("slot-pace", "stripe", "pace")) for x in out["fiveReset"]["shapes"]))
        # no opening point: ruler anchored at the current edge, no measured consumption or static legend
        self.assertEqual(out["noSlot"]["byRow"][0]["weekly"], ["1 full 5h ≈ 10pp weekly (9.6–10.4pp)"])
        self.assertIn("slot@60%+10%", out["noSlot"]["shapes"])
        self.assertEqual(out["contradict"]["byRow"][0]["weekly"], ["1 full 5h ≈ 10pp weekly (9.6–10.4pp)"])
        # slot box near the full end is clipped to the bar, not shifted
        self.assertIn("slot@0%+5%", out["edge"]["shapes"])
        self.assertFalse(any(s.startswith(("cut@", "slot@", "stripe@")) for s in out["weak"]["shapes"]))
        self.assertEqual(out["weak"]["byRow"][0]["weekly"], ["Weekly ruler withheld · change within rounding error"])
        self.assertNotIn("preliminary estimate", out["weak"]["toggles"][1]["label"])
        # wide bounds: shown as a range on weekly row without static note
        self.assertEqual(out["wide"]["byRow"][0]["weekly"], ["Preliminary · 1 full 5h ≈ 10pp weekly (6–14pp)"])
        # v2 payload without confidence field defaults to solid precise
        self.assertTrue(any(s.startswith("cut@") for s in out["v2NoConf"]["shapes"]))
        self.assertFalse(any("prelim" in s for s in out["v2NoConf"]["shapes"]))
        # old v1 payload: no stripe, no ruler, no crash
        self.assertNotIn("3.25", out["v1"]["opened"][0])
        self.assertNotIn("full 5h", out["v1"]["opened"][0])
        self.assertIn("Activity data unavailable", out["legacy"]["meta"])
        self.assertIn("FG/BG —", out["legacy"]["closed"][0])
        self.assertEqual(out["btn"], "Activity")
        self.assertEqual(out["activeBtn"], "btn active")
        self.assertEqual(out["savedMode"], "paseo")
        # Toggling back to native Paseo mode removes all Activity elements while preserving AGY order
        self.assertNotIn("BG", " ".join(out["nativeOrder"]["cards"]))
        self.assertEqual(out["nativeOrder"]["shapes"], [])
        self.assertEqual(out["nativeOrder"]["toggles"], 0)
        self.assertEqual(out["nativeOrder"]["rowIds"][0], ["gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"])
        self.assertEqual(out["nativeOrder"]["rowIds"][1],
                         ["extra-top", "gemini-5h", "extra-mid", "gemini-weekly", "3p-weekly", "extra-bot"])
        self.assertEqual(out["nativeOrder"]["rowIds"][2], ["gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"])

    def test_activity_mode_ko(self):
        out = self.run_js("ko-KR", '"paseo-usage-mode": "activity"')
        self.assertIn("|FG 1 · BG 2|", out["fresh"]["closed"][0])
        self.assertIn("|BG 2개|", out["bgOnlyLegacy"]["closed"][0])
        self.assertIn("|FG/BG —|", out["partialRunning"]["closed"][0])
        self.assertEqual(out["fresh"]["runDetailsOpened"][0]["lines"], [
            "claude-sonnet-5-5 | medium | BG 2",
            "claude-opus-5-5 | high | FG 1",
        ])
        self.assertEqual(out["fresh"]["runDetailsOpened"][1]["lines"], ["실행 중인 에이전트 없음"])
        self.assertEqual(out["stale"]["runDetailsOpened"][0]["lines"], ["실행 중인 FG/BG 수를 확인할 수 없음"])
        self.assertEqual(out["badRunningDetails"]["runDetailsOpened"][0]["lines"], ["실행 중인 모델·추론 정보를 확인할 수 없음"])
        self.assertEqual(out["unknownModelRun"]["runDetailsOpened"][0]["lines"], ["모델 미상 | FG 1"])
        self.assertEqual(out["mergedModelRun"]["runDetailsOpened"][0]["lines"], [
            "claude-opus-5-5 | high | FG 1 · BG 2",
            "claude-sonnet-5-5 | high | BG 1",
            "claude-sonnet-5-5 | medium | FG 1",
        ])
        self.assertIn("|6.3/10회|", out["fresh"]["closed"][0])
        self.assertIn("|≈7/10회|", out["prelim"]["closed"][0])
        self.assertNotIn("경과", out["fresh"]["closed"][0])
        claude_rows = out["fresh"]["byRow"][0]
        self.assertEqual(claude_rows["five_hour"], ["5시간 중 40% 경과"])
        self.assertEqual(claude_rows["weekly"], [
            "5시간 1회분 ≈ 주간 10%p (9.6–10.4%p)",
            "이번 5시간 3/10%p 사용",
        ])
        self.assertEqual(out["prelim"]["byRow"][0]["weekly"][0], "초기 추정 · 5시간 1회분 ≈ 주간 10%p (5–16%p)")
        self.assertEqual(out["weak"]["byRow"][0]["weekly"], ["주간 눈금 보류 · 변화량 부족 (반올림 오차 범위 내)"])
        self.assertEqual(out["limitedEarly"]["byRow"][0]["five_hour"], [
            "5시간 중 40% 경과",
            "주간 한도로 제한 (실사용 25.3–70%) · 주간 리셋 전까지",
        ])
        self.assertEqual(out["idleLimited"]["byRow"][0]["five_hour"], ["주간 한도로 제한"])
        for removed in ("30% 사용", "시작점", "회분 남음", "관측 ", "테두리는", "왼쪽의 어두운", "좁혀짐"):
            self.assertNotIn(removed, out["fresh"]["opened"][0])
            self.assertNotIn(removed, out["prelim"]["opened"][0])
            self.assertNotIn(removed, out["limitedEarly"]["opened"][0])
        self.assertEqual(out["btn"], "활동")

    def test_narrow_width_layout_rules(self):
        m = re.search(r"@media \(max-width: 420px\) \{(.*?)\n  \}", self.html, re.S)
        self.assertIsNotNone(m)
        for rule in ("header { flex-wrap: wrap; }", ".card-title { flex-wrap: wrap; }", ".card-head { flex-wrap: wrap; }"):
            self.assertIn(rule, m.group(1))
        self.assertIn("white-space: nowrap", self.html.split(".act-chip {", 1)[1].split("}", 1)[0])


if __name__ == "__main__":
    unittest.main()
