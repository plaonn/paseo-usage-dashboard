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

    def test_delta_unavailable_when_provider_unavailable_or_different_reset(self):
        for i in range(16):
            self.run_at([raw_account("claude", 10 + i, T0 + i * 60)], T0 + i * 60)
        _, acc = self.run_at([raw_account("claude", 25, T0 + 15 * 60, status="error")], T0 + 15 * 60 + 30)
        self.assertEqual(acc["claude"]["activity"]["windows"][0]["status"], "unavailable")
        # card now renders a different reset than the last stored observation
        _, acc = self.run_at([raw_account("claude", 25, T0 + 15 * 60, reset=T0 + 9 * 3600)], T0 + 15 * 60 + 40)
        self.assertEqual(acc["claude"]["activity"]["windows"][0]["delta15m"], None)
        self.assertEqual(acc["claude"]["activity"]["windows"][0]["status"], "reset")

    def test_delta_over_15_minutes_same_window(self):
        for i in range(16):
            meta, acc = self.run_at([raw_account("claude", 10 + i * 0.5, T0 + i * 60)], T0 + i * 60 + 5)
        w = acc["claude"]["activity"]["windows"][0]
        self.assertEqual(w, {"id": "five_hour", "delta15m": 7.5, "status": "ok"})
        self.assertEqual(meta["deltaMinutes"], 15)
        self.assertEqual(meta["sampledAt"], iso(T0 + 15 * 60).replace(".000", ""))

    def test_irregular_seconds_and_same_minute_updates(self):
        for offset, used in [(0, 10), (40, 14), (910, 20)]:
            t = T0 + offset
            _, accounts = self.run_at([raw_account("claude", used, t)], t)
        self.assertEqual(accounts["claude"]["activity"]["windows"][0],
                         {"id": "five_hour", "status": "ok", "estimated": True, "delta15m": 9})

    def test_bracket_limits_and_monotonicity(self):
        def delta(points):
            samples = [{"t": t, "u": u, "r": 5000} for t, u in points + [(1200, 30)]]
            return collect.window_delta(samples, 1200, (1200, 5000, 30))
        self.assertEqual(delta([(0, 10), (600, 20)]), (15, "estimated"))
        self.assertEqual(delta([(0, 10), (601, 20)]), (None, "noBaseline"))
        self.assertEqual(delta([(301, 10)]), (None, "noBaseline"))
        self.assertEqual(delta([(300, 10), (600, 20), (700, 15)]), (None, "reset"))

    def test_cached_observation_is_not_a_new_sample_and_no_baseline(self):
        for i in range(16):  # provider cache: observedAt never changes
            _, acc = self.run_at([raw_account("claude", 10, T0)], T0 + i * 60)
        w = acc["claude"]["activity"]["windows"][0]
        self.assertIsNone(w["delta15m"])
        self.assertEqual(w["status"], "stale")
        state = json.loads(read(self.cfg["activityStateFile"]))
        series = list(state["pools"].values())[0]["five_hour"]
        self.assertEqual(len(series), 1)

    def test_reset_between_samples_is_unavailable_not_zero(self):
        self.run_at([raw_account("claude", 80, T0, reset=T0 + 300)], T0)
        _, acc = self.run_at([raw_account("claude", 2, T0 + 900, reset=T0 + 300 + 18000)], T0 + 900)
        w = acc["claude"]["activity"]["windows"][0]
        self.assertEqual((w["delta15m"], w["status"]), (None, "reset"))

    def test_stale_latest_and_missing_baseline(self):
        _, acc = self.run_at([raw_account("claude", 10, T0)], T0 + 60)
        self.assertEqual(acc["claude"]["activity"]["windows"][0]["status"], "noBaseline")
        _, acc = self.run_at([raw_account("claude", 10, T0)], T0 + 11 * 60)
        self.assertEqual(acc["claude"]["activity"]["windows"][0]["status"], "stale")

    def test_samples_bounded(self):
        for i in range(300):
            self.run_at([raw_account("claude", i / 10, T0 + i * 60)], T0 + i * 60)
        state = json.loads(read(self.cfg["activityStateFile"]))
        series = list(state["pools"].values())[0]["five_hour"]
        self.assertLessEqual(len(series), collect.MAX_SAMPLES)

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
        self.assertEqual(set(acc["claude"]["activity"]), {"running", "windows"})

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
const acct = {key: "claude", name: "Claude", status: "available", observedAt: _iso(_now - 120000),
  activity: {running: 2, windows: [{id: "five_hour", delta15m: 3.25, status: "ok"},
                                   {id: "weekly", delta15m: null, status: "reset"}]},
  windows: [{id: "five_hour", label: "Session", resetsAt: _iso(_now + 3600000), usedPct: 20}, {id: "weekly", label: "Weekly", usedPct: 10}]};
const docs = {
  fresh: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now - 60000), deltaMinutes: 15},
          accounts: [acct, {key: "codex", name: "Codex", status: "available", observedAt: _iso(_now),
                            activity: {running: 0, windows: []},
                            windows: [{id: "five_hour", label: "Session", usedPct: 0}]}]},
  stale: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now - 200000), deltaMinutes: 15},
          accounts: [acct]},
  future: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now + 600000), deltaMinutes: 15},
          accounts: [{...acct, observedAt: _iso(_now + 600000)}]},
  oldObs: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now), deltaMinutes: 15},
          accounts: [{...acct, observedAt: _iso(_now - 700000)}]},
  unavailable: {generatedAt: _iso(_now), activity: {version: 1, sampledAt: _iso(_now), deltaMinutes: 15},
          accounts: [{...acct, status: "error"}]},
  legacy: {generatedAt: _iso(_now), accounts: [{key: "claude", name: "Claude", status: "available",
          windows: [{id: "five_hour", label: "Session", resetsAt: _iso(_now + 3600000), usedPct: 20}]}]},
};
const flat = n => [n.textContent ?? "", ...(n.children || []).map(flat)].join("|");
const out = {};
for (const [k, d] of Object.entries(docs)) {
  render(d);
  out[k] = {cards: elements.get("app").children.map(flat), meta: elements.get("meta").textContent};
}
out.btn = elements.get("modeActivity").textContent;
out.activeBtn = elements.get("modeActivity").className;
document.getElementById("modePaseo").onclick();
out.savedMode = store["paseo-usage-mode"];
render(docs.fresh);
out.afterToggle = elements.get("app").children.map(flat);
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
        self.assertNotIn("BG", joined)
        self.assertNotIn("pp", joined)
        self.assertEqual(out["activeBtn"], "btn")

    def test_activity_mode_en(self):
        out = self.run_js("en", '"paseo-usage-mode": "activity"')
        claude, codex = out["fresh"]["cards"]
        self.assertIn("|BG 2|", claude)
        self.assertIn("15m 3.25pp", claude)
        self.assertNotIn("15m n/a", claude)      # reset -> unavailable, not zero
        self.assertIn("|BG 0|", codex)        # real zero stays zero
        self.assertNotIn("15m n/a", codex)       # missing delta entry
        # BG count stale after ~3 missed polls, but delta freshness is independent
        self.assertIn("BG —", out["stale"]["cards"][0])
        self.assertIn("15m 3.25pp", out["stale"]["cards"][0])
        # far-future timestamps rejected for both
        self.assertIn("BG —", out["future"]["cards"][0])
        self.assertNotIn("3.25", out["future"]["cards"][0])
        # old observation or unavailable provider: no delta presented as current
        self.assertIn("|BG 2|", out["oldObs"]["cards"][0])
        self.assertNotIn("3.25", out["oldObs"]["cards"][0])
        self.assertNotIn("3.25", out["unavailable"]["cards"][0])
        self.assertIn("Activity data unavailable", out["legacy"]["meta"])
        self.assertIn("BG —", out["legacy"]["cards"][0])
        self.assertEqual(out["btn"], "Activity")
        self.assertEqual(out["activeBtn"], "btn active")
        self.assertEqual(out["savedMode"], "paseo")
        self.assertNotIn("BG", " ".join(out["afterToggle"]))

    def test_activity_mode_ko(self):
        out = self.run_js("ko-KR", '"paseo-usage-mode": "activity"')
        claude = out["fresh"]["cards"][0]
        self.assertIn("|BG 2개|", claude)
        self.assertIn("15분 3.25%p", claude)
        self.assertNotIn("15분 비교 불가", claude)
        self.assertEqual(out["btn"], "활동")

    def test_narrow_width_layout_rules(self):
        m = re.search(r"@media \(max-width: 420px\) \{(.*?)\n  \}", self.html, re.S)
        self.assertIsNotNone(m)
        for rule in ("header { flex-wrap: wrap; }", ".card-title { flex-wrap: wrap; }", ".card-head { flex-wrap: wrap; }"):
            self.assertIn(rule, m.group(1))
        self.assertIn("white-space: nowrap", self.html.split(".act-chip {", 1)[1].split("}", 1)[0])


if __name__ == "__main__":
    unittest.main()
