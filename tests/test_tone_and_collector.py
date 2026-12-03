import json
import os
import re
import shutil
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "collector"))

import collect  # noqa: E402


INDEX_HTML = os.path.join(REPO_ROOT, "server", "index.html")


def extract_tone_helpers():
    with open(INDEX_HTML, encoding="utf-8") as f:
        html = f.read()
    m = re.search(
        r"(function usedPercent\(w\).*?function resolveTone\(w, forecastAt, nowMs, pace\) \{.*?\n\})",
        html,
        re.S,
    )
    if not m:
        raise AssertionError("Could not find tone helper functions in server/index.html")
    m_pace = re.search(r"(function fmtPace\(pace, nowMs, tr\) \{.*?\n\})", html, re.S)
    if not m_pace:
        raise AssertionError("Could not find fmtPace in server/index.html")
    return m.group(1) + "\n" + m_pace.group(1), html


class TestCollectorSanitize(unittest.TestCase):
    def test_preserves_pace_fields_and_strips_identity(self):
        raw = [
            {
                "id": "claude:secret-account-id",
                "sourceId": "claude",
                "sourceLabel": "Claude",
                "account": {"label": "user@example.com"},
                "fetchedAt": "2026-12-03T12:18:29.277Z",
                "successfulAt": "2026-12-03T12:18:29.927Z",
                "report": {
                    "status": "available",
                    "planLabel": "Pro ai",
                    "observedAt": "2026-12-03T12:18:28.000Z",
                    "windows": [
                        {
                            "id": "five_hour",
                            "label": "Session",
                            "usedPct": 63,
                            "remainingPct": 37,
                            "resetsAt": "2026-12-03T14:09:59.800Z",
                            "durationSeconds": 18000,
                            "runsOutAt": "2026-12-03T14:00:00.000Z",
                            "tone": "ok",
                        }
                    ],
                },
            }
        ]
        sanitized = collect.sanitize(raw)
        self.assertEqual(len(sanitized), 1)
        acct = sanitized[0]
        self.assertNotIn("account", acct)
        self.assertNotIn("id", acct)
        self.assertEqual(acct["successfulAt"], "2026-12-03T12:18:29.927Z")
        self.assertEqual(acct["observedAt"], "2026-12-03T12:18:28.000Z")
        win = acct["windows"][0]
        self.assertEqual(win["durationSeconds"], 18000)
        self.assertEqual(win["runsOutAt"], "2026-12-03T14:00:00.000Z")
        self.assertEqual(win["tone"], "ok")


class TestPaseoToneAndPalette(unittest.TestCase):
    def test_palette_matches_paseo_dark_theme(self):
        _, html = extract_tone_helpers()
        self.assertIn("--ok: #6cb17b;", html)
        self.assertIn("--warning: #c09664;", html)
        self.assertIn("--danger: #d8847b;", html)

    def test_resolve_tone_matches_paseo_pace_rules(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        helpers, _ = extract_tone_helpers()
        now_ms = 1796299110000  # 2026-12-03T12:18:30.000Z
        forecast_at = "2026-12-03T12:18:29.927Z"
        cases = [
            (
                "claude_5h_runs_out_overrides_ok",
                {
                    "usedPct": 63,
                    "remainingPct": 37,
                    "resetsAt": "2026-12-03T14:09:59.800Z",
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "danger",
            ),
            (
                "claude_weekly_runs_out_overrides_ok",
                {
                    "usedPct": 60,
                    "remainingPct": 40,
                    "resetsAt": "2026-12-07T12:59:59.800Z",
                    "durationSeconds": 604800,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "danger",
            ),
            (
                "tight_pace_90_to_100_overrides_ok_to_warning",
                {
                    "usedPct": 46,
                    "remainingPct": 54,
                    "resetsAt": "2026-12-03T14:48:29.927Z",  # 2.5h left of 5h -> 50% elapsed -> 92% projected
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "warning",
            ),
            (
                "on_track_pace_overrides_to_default",
                {
                    "usedPct": 14,
                    "remainingPct": 86,
                    "resetsAt": "2026-12-03T13:04:22.000Z",
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "default",
            ),
            (
                "explicit_runsOutAt_before_reset_is_danger",
                {
                    "usedPct": 40,
                    "remainingPct": 60,
                    "resetsAt": "2026-12-03T16:00:00.000Z",
                    "runsOutAt": "2026-12-03T15:00:00.000Z",
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "danger",
            ),
            (
                "reached_100_pct_is_danger",
                {
                    "usedPct": 100,
                    "remainingPct": 0,
                    "resetsAt": "2026-12-04T02:40:40.000Z",
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "danger",
            ),
            (
                "missing_duration_falls_back_to_window_tone",
                {
                    "usedPct": 44,
                    "remainingPct": 56,
                    "resetsAt": "2026-12-08T06:36:47.000Z",
                    "tone": "warning",
                },
                forecast_at,
                now_ms,
                "warning",
            ),
            (
                "missing_tone_and_duration_falls_back_to_used_pct_thresholds",
                {
                    "usedPct": 91,
                    "remainingPct": 9,
                    "resetsAt": "2026-12-08T06:36:47.000Z",
                },
                forecast_at,
                now_ms,
                "danger",
            ),
            (
                "missing_tone_70_to_90_falls_back_to_warning",
                {
                    "usedPct": 70,
                    "remainingPct": 30,
                    "resetsAt": "2026-12-08T06:36:47.000Z",
                },
                forecast_at,
                now_ms,
                "warning",
            ),
            (
                "elapsed_below_min_threshold_falls_back_to_window_tone",
                {
                    "usedPct": 5,
                    "remainingPct": 95,
                    "resetsAt": "2026-12-03T17:17:59.927Z",  # only 30s elapsed (< 60s min)
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "ok",
            ),
            (
                "expired_reset_falls_back_to_window_tone",
                {
                    "usedPct": 80,
                    "remainingPct": 20,
                    "resetsAt": "2026-12-03T12:00:00.000Z",
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                forecast_at,
                now_ms,
                "ok",
            ),
        ]

        script = (
            helpers
            + "\nconst cases = "
            + json.dumps(cases)
            + ";\nconst out = cases.map(([name, w, f, n, want]) => ({name, got: resolveTone(w, f, n), want}));\n"
            + "console.log(JSON.stringify(out));\n"
        )
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        for row in json.loads(proc.stdout):
            with self.subTest(case=row["name"]):
                self.assertEqual(row["got"], row["want"])

    def test_fmt_pace_labels(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        helpers, _ = extract_tone_helpers()
        script = helpers + """
const trKo = {
  limitReached: "한도에 도달함",
  mayHaveRunOut: "한도를 소진했을 수 있음",
  runsOutAt: s => s + "에 한도에 도달",
  absTime: (t, days) => "T+" + days + "d",
};
const trEn = {
  limitReached: "Limit reached",
  mayHaveRunOut: "May have run out",
  runsOutAt: s => "runs out " + s,
  absTime: (t, days) => "T+" + days + "d",
};
const now = Date.parse("2026-12-03T12:18:30.000Z");
console.log(JSON.stringify({
  koFuture: fmtPace({kind: "runsOut", at: "2026-12-05T12:18:30.000Z"}, now, trKo),
  enFuture: fmtPace({kind: "runsOut", at: "2026-12-05T12:18:30.000Z"}, now, trEn),
  koPast: fmtPace({kind: "runsOut", at: "2026-12-03T12:00:00.000Z"}, now, trKo),
  enPast: fmtPace({kind: "runsOut", at: "2026-12-03T12:00:00.000Z"}, now, trEn),
  reached: fmtPace({kind: "reached"}, now, trKo),
  tight: fmtPace({kind: "tight"}, now, trKo),
  onTrack: fmtPace({kind: "onTrack"}, now, trKo),
  unknown: fmtPace({kind: "unknown"}, now, trKo),
}));
"""
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        got = json.loads(proc.stdout)
        self.assertEqual(got["koFuture"], "T+2d에 한도에 도달")
        self.assertEqual(got["enFuture"], "runs out T+2d")
        self.assertEqual(got["koPast"], "한도를 소진했을 수 있음")
        self.assertEqual(got["enPast"], "May have run out")
        self.assertEqual(got["reached"], "한도에 도달함")
        self.assertIsNone(got["tight"])
        self.assertIsNone(got["onTrack"])
        self.assertIsNone(got["unknown"])


if __name__ == "__main__":
    unittest.main()
