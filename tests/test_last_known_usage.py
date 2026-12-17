import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "collector"))

import collect  # noqa: E402

INDEX_HTML = os.path.join(REPO_ROOT, "server", "index.html")
T0 = 1_800_000_000


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def raw_available(
    src="claude",
    rid="claude:secret-account-1",
    observed=T0,
    five_used=48,
    weekly_used=80,
    five_reset=T0 + 2 * 3600,
    weekly_reset=T0 + 3 * 86400,
    plan="Pro",
    include_balance=True,
):
    return {
        "id": rid,
        "sourceId": src,
        "sourceLabel": src.title(),
        "account": {"label": "user@example.com"},
        "fetchedAt": iso(observed),
        "successfulAt": iso(observed),
        "report": {
            "status": "available",
            "planLabel": plan,
            "observedAt": iso(observed),
            "windows": [
                {
                    "id": "five_hour",
                    "label": "5-hour",
                    "usedPct": five_used,
                    "remainingPct": 100 - five_used,
                    "resetsAt": iso(five_reset),
                    "durationSeconds": 18000,
                    "tone": "ok",
                },
                {
                    "id": "weekly",
                    "label": "Weekly",
                    "usedPct": weekly_used,
                    "remainingPct": 100 - weekly_used,
                    "resetsAt": iso(weekly_reset),
                    "durationSeconds": 604800,
                    "tone": "warning",
                },
            ],
            "balances": (
                [{"label": "Credits", "remaining": 12, "unit": "credits", "tone": "ok"}]
                if include_balance
                else []
            ),
            "details": [{"label": "Tier", "value": "Standard", "tone": "ok"}],
        },
    }


def raw_unavailable(src="claude", rid="claude:secret-account-1", fetched=T0 + 7200, kind="expired", windows=None):
    rep = {
        "status": "unavailable",
        "problem": {"kind": kind, "refreshedBy": src},
    }
    if windows is not None:
        rep["windows"] = windows
    return {
        "id": rid,
        "sourceId": src,
        "sourceLabel": src.title(),
        "account": {},
        "fetchedAt": iso(fetched),
        "report": rep,
    }


FAKE_PASEO = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:2] == ["usage", "ls"]:
    print(open(os.environ["FAKE_USAGE"]).read())
elif a[:1] == ["ls"]:
    print(json.dumps([
        {"id": "ag-1", "provider": "claude/claude-opus-5-5", "thinking": "high",
         "status": "running", "background": False, "workspaceId": "ws-1"},
    ]))
elif a[:2] == ["workspace", "ls"]:
    print(json.dumps([{"workspaceId": "ws-1", "background": False}]))
else:
    sys.exit(2)
"""


class LastKnownCollectorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.last_known = os.path.join(self.dir, "last_known.json")
        self.activity_state = os.path.join(self.dir, "activity_samples.json")
        self.cfg = {
            "lastKnownFile": self.last_known,
            "activityStateFile": self.activity_state,
        }

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_caches_available_restores_on_failure_and_recovers_cleanly(self):
        # 1. Live available fetch populates last_known.json without raw identity
        raw1 = [raw_available()]
        accts1 = collect.sanitize(raw1)
        collect.apply_last_known(self.cfg, raw1, accts1, T0)
        self.assertNotIn("cached", accts1[0])
        self.assertEqual(oct(os.stat(self.last_known).st_mode & 0o777), "0o600")
        stored_text = read(self.last_known)
        self.assertNotIn("secret-account-1", stored_text)
        self.assertNotIn("user@example.com", stored_text)

        # 2. Subsequent unavailable fetch restores sanitized snapshot + cached=True
        t_fail = T0 + 3 * 3600
        raw2 = [raw_unavailable(fetched=t_fail, kind="expired")]
        accts2 = collect.sanitize(raw2)
        collect.apply_last_known(self.cfg, raw2, accts2, t_fail)
        acct = accts2[0]
        self.assertEqual(acct["status"], "unavailable")
        self.assertEqual(acct["problem"], "expired")
        self.assertTrue(acct["cached"])
        self.assertEqual(acct["plan"], "Pro")
        self.assertEqual(acct["successfulAt"], iso(T0))
        self.assertEqual(acct["observedAt"], iso(T0))
        self.assertEqual(len(acct["windows"]), 2)
        self.assertEqual(acct["windows"][0]["remainingPct"], 52)
        self.assertEqual(acct["windows"][1]["remainingPct"], 20)
        self.assertEqual(acct["balances"], [{"label": "Credits", "remaining": 12, "unit": "credits", "tone": "ok"}])
        self.assertEqual(acct["details"], [{"label": "Tier", "value": "Standard", "tone": "ok"}])

        # 3. Live recovery refreshes cache and drops cached flag
        t_ok = T0 + 4 * 3600
        raw3 = [raw_available(observed=t_ok, five_used=10, weekly_used=82)]
        accts3 = collect.sanitize(raw3)
        collect.apply_last_known(self.cfg, raw3, accts3, t_ok)
        self.assertNotIn("cached", accts3[0])
        self.assertEqual(accts3[0]["windows"][0]["remainingPct"], 90)
        self.assertEqual(accts3[0]["successfulAt"], iso(t_ok))

    def test_different_account_id_never_inherits_old_cache(self):
        raw1 = [raw_available(rid="claude:account-old")]
        accts1 = collect.sanitize(raw1)
        collect.apply_last_known(self.cfg, raw1, accts1, T0)

        raw2 = [raw_unavailable(rid="claude:account-new", fetched=T0 + 600)]
        accts2 = collect.sanitize(raw2)
        collect.apply_last_known(self.cfg, raw2, accts2, T0 + 600)
        self.assertNotIn("cached", accts2[0])
        self.assertEqual(accts2[0]["windows"], [])
        self.assertIsNone(accts2[0]["plan"])
        self.assertIsNone(accts2[0]["successfulAt"])

    def test_preserves_provider_supplied_windows_on_unavailable(self):
        raw1 = [raw_available(five_used=50)]
        collect.apply_last_known(self.cfg, raw1, collect.sanitize(raw1), T0)

        provider_win = [{"id": "five_hour", "label": "5-hour", "usedPct": 12, "remainingPct": 88,
                         "resetsAt": iso(T0 + 4 * 3600), "durationSeconds": 18000, "tone": "ok"}]
        raw2 = [raw_unavailable(fetched=T0 + 600, windows=provider_win)]
        accts2 = collect.sanitize(raw2)
        collect.apply_last_known(self.cfg, raw2, accts2, T0 + 600)
        self.assertNotIn("cached", accts2[0])
        self.assertEqual(accts2[0]["windows"][0]["remainingPct"], 88)

    def test_ttl_expiry_and_future_skew_guard(self):
        raw1 = [raw_available(observed=T0)]
        collect.apply_last_known(self.cfg, raw1, collect.sanitize(raw1), T0)

        # Future skew (clock jumped behind cache entry by > FUTURE_SKEW_SEC) -> not restored
        raw_past = [raw_unavailable(fetched=T0 - 120)]
        accts_past = collect.sanitize(raw_past)
        collect.apply_last_known(self.cfg, raw_past, accts_past, T0 - 120)
        self.assertNotIn("cached", accts_past[0])
        self.assertEqual(accts_past[0]["windows"], [])

        # Within 7-day TTL -> restored
        t_within = T0 + collect.LAST_KNOWN_TTL_SEC
        raw_within = [raw_unavailable(fetched=t_within)]
        accts_within = collect.sanitize(raw_within)
        collect.apply_last_known(self.cfg, raw_within, accts_within, t_within)
        self.assertTrue(accts_within[0]["cached"])
        self.assertEqual(len(accts_within[0]["windows"]), 2)

        # Past 7-day TTL -> not restored and pruned from disk
        t_expired = T0 + collect.LAST_KNOWN_TTL_SEC + 1
        raw_exp = [raw_unavailable(fetched=t_expired)]
        accts_exp = collect.sanitize(raw_exp)
        collect.apply_last_known(self.cfg, raw_exp, accts_exp, t_expired)
        self.assertNotIn("cached", accts_exp[0])
        self.assertEqual(accts_exp[0]["windows"], [])
        saved = json.loads(read(self.last_known))
        self.assertEqual(saved["pools"], {})

    def test_corrupt_cache_file_recovers_safely(self):
        with open(self.last_known, "w", encoding="utf-8") as f:
            f.write("{not valid json")
        raw1 = [raw_available(observed=T0)]
        accts1 = collect.sanitize(raw1)
        collect.apply_last_known(self.cfg, raw1, accts1, T0)
        saved = json.loads(read(self.last_known))
        self.assertEqual(len(saved["pools"]), 1)

    def test_cached_windows_never_enter_activity_segments_or_rulers_while_running_stays_live(self):
        agents = {
            "agents": [
                {"id": "ag-1", "provider": "claude/claude-opus-5-5", "thinking": "high",
                 "status": "running", "background": False, "workspaceId": "ws-1"},
            ],
            "workspaces": [{"workspaceId": "ws-1", "background": False}],
        }
        # First poll: available -> populates both last_known and activity segment
        raw1 = [raw_available(observed=T0, five_used=20, weekly_used=40)]
        accts1 = collect.sanitize(raw1)
        collect.apply_last_known(self.cfg, raw1, accts1, T0)
        collect.collect_activity(self.cfg, "paseo", raw1, accts1, T0, agents_fn=lambda _b: agents)
        act_before = json.loads(read(self.activity_state))["pairs"]

        # Second poll: unavailable (cached windows restored)
        t2 = T0 + 120
        raw2 = [raw_unavailable(fetched=t2)]
        accts2 = collect.sanitize(raw2)
        collect.apply_last_known(self.cfg, raw2, accts2, t2)
        collect.collect_activity(self.cfg, "paseo", raw2, accts2, t2, agents_fn=lambda _b: agents)
        act_after = json.loads(read(self.activity_state))["pairs"]

        self.assertTrue(accts2[0]["cached"])
        self.assertEqual(act_after, act_before)
        self.assertEqual(accts2[0]["activity"]["ruler"], {"status": "unavailable"})
        self.assertEqual(accts2[0]["activity"]["runningFg"], 1)
        self.assertEqual(accts2[0]["activity"]["running"], 0)
        self.assertEqual(accts2[0]["activity"]["runningDetails"], [
            {"kind": "fg", "count": 1, "model": "claude-opus-5-5", "thinking": "high"},
        ])

    def test_main_publishes_cached_snapshot_on_transition_to_unavailable(self):
        fake = os.path.join(self.dir, "paseo")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(FAKE_PASEO)
        os.chmod(fake, 0o755)
        usage_in = os.path.join(self.dir, "usage_in.json")
        out_path = os.path.join(self.dir, "out.json")
        cfg_path = os.path.join(self.dir, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "paseoBin": fake,
                "output": out_path,
                "stateFile": os.path.join(self.dir, "push.json"),
                "lastKnownFile": self.last_known,
                "activityStateFile": self.activity_state,
                "heartbeatSeconds": 3600,
            }, f)
        env = dict(os.environ, FAKE_USAGE=usage_in)
        collector = os.path.join(REPO_ROOT, "collector", "collect.py")
        now_s = int(time.time())

        # Step 1: available
        with open(usage_in, "w", encoding="utf-8") as f:
            json.dump([raw_available(observed=now_s, five_reset=now_s + 7200, weekly_reset=now_s + 86400)], f)
        subprocess.run([sys.executable, collector, "--config", cfg_path], check=True, env=env, capture_output=True)
        doc1 = json.loads(read(out_path))
        self.assertEqual(doc1["accounts"][0]["status"], "available")
        self.assertNotIn("cached", doc1["accounts"][0])

        # Step 2: unavailable -> immediately republished with cached usage + live FG/BG
        with open(usage_in, "w", encoding="utf-8") as f:
            json.dump([raw_unavailable(fetched=now_s + 60, kind="expired")], f)
        subprocess.run([sys.executable, collector, "--config", cfg_path], check=True, env=env, capture_output=True)
        doc2 = json.loads(read(out_path))
        acct2 = doc2["accounts"][0]
        self.assertEqual(acct2["status"], "unavailable")
        self.assertEqual(acct2["problem"], "expired")
        self.assertTrue(acct2["cached"])
        self.assertEqual(acct2["plan"], "Pro")
        self.assertEqual(acct2["successfulAt"], iso(now_s))
        self.assertEqual(len(acct2["windows"]), 2)
        self.assertEqual(acct2["activity"]["runningFg"], 1)
        self.assertEqual(acct2["activity"]["ruler"], {"status": "unavailable"})


RENDER_HARNESS = r"""
const navigator = {language: %(lang)s};
const store = {%(store)s};
const localStorage = {getItem: k => store[k] ?? null, setItem(k, v) { store[k] = v; }};
const fetch = () => new Promise(() => {});
const setInterval = () => {};
const _now = Date.parse("2026-12-18T02:00:00.000Z");
Date.now = () => _now;
function makeEl(tag) {
  const el = {
    tag, className: "", textContent: "", title: "", id: "", hidden: false,
    children: [], style: {}, attrs: {},
    classList: {
      add(...cs) { el.className = [...new Set([...el.className.split(/\s+/).filter(Boolean), ...cs])].join(" "); },
      toggle(c, on) {
        const s = new Set(el.className.split(/\s+/).filter(Boolean));
        const next = on == null ? !s.has(c) : Boolean(on);
        if (next) s.add(c); else s.delete(c);
        el.className = [...s].join(" ");
        return next;
      },
    },
    setAttribute(k, v) { el.attrs[k] = String(v); },
    getAttribute(k) { return el.attrs[k] ?? null; },
    append(...nodes) { el.children.push(...nodes); },
    replaceChildren() { el.children = []; },
  };
  return el;
}
const elements = new Map();
const document = {
  documentElement: {}, body: makeEl("body"),
  createElement: makeEl, addEventListener() {},
  querySelectorAll() { return []; },
  getElementById(id) { if (!elements.has(id)) elements.set(id, makeEl("div")); return elements.get(id); },
};
%(script)s
const H = 3600000;
const _iso = ms => new Date(ms).toISOString();
const doc = {
  generatedAt: _iso(_now),
  activity: {version: 2, sampledAt: _iso(_now - 30000)},
  accounts: [
    // 0: unavailable with cached snapshot (one passed 5h reset, one future weekly reset with aggressive pace)
    {
      key: "claude", source: "claude", name: "Claude", plan: "Pro",
      status: "unavailable", problem: "expired", cached: true,
      fetchedAt: _iso(_now),
      successfulAt: _iso(_now - 2 * H),
      observedAt: _iso(_now - 2 * H),
      activity: {
        running: 0, runningFg: 1,
        runningDetails: [{kind: "fg", count: 1, model: "claude-opus-5-5", thinking: "high"}],
        ruler: {status: "unavailable"},
      },
      windows: [
        {id: "five_hour", label: "5-hour", usedPct: 60, remainingPct: 40,
         resetsAt: _iso(_now - 30 * 60000), durationSeconds: 18000, tone: "danger"},
        {id: "weekly", label: "Weekly", usedPct: 98, remainingPct: 2,
         resetsAt: _iso(_now + 36 * H), durationSeconds: 604800,
         runsOutAt: _iso(_now + H), tone: "danger"},
      ],
      balances: [{label: "Credits", remaining: 5, unit: "credits", tone: "ok"}],
    },
    // 1: unavailable with NO cached snapshot
    {
      key: "codex", source: "codex", name: "Codex", plan: null,
      status: "unavailable", problem: "expired",
      fetchedAt: _iso(_now), successfulAt: null, observedAt: null,
      activity: {running: 0, runningFg: 0, runningDetails: [], ruler: {status: "unavailable"}},
      windows: [], balances: [], details: [],
    },
    // 2: defensive case: status=available but cached=true still suppresses activity overlays & pace
    {
      key: "antigravity", source: "antigravity", name: "Antigravity", plan: null,
      status: "available", cached: true,
      fetchedAt: _iso(_now), successfulAt: _iso(_now - 5 * 60000), observedAt: _iso(_now - 5 * 60000),
      activity: {
        running: 0, runningFg: 0, runningDetails: [],
        rulers: [{status: "ok", confidence: "precise", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly",
                  slotPct: 20, slotLow: 19.2, slotHigh: 20.8}],
      },
      windows: [
        {id: "gemini-5h", label: "Gemini · 5h", usedPct: 40, remainingPct: 60,
         resetsAt: _iso(_now + 2 * H), durationSeconds: 18000, tone: "warning"},
        {id: "gemini-weekly", label: "Gemini · Weekly", usedPct: 50, remainingPct: 50,
         resetsAt: _iso(_now + 48 * H), durationSeconds: 604800, tone: "warning"},
      ],
    },
  ],
};
const walk = (n, acc = []) => { acc.push(n); (n.children || []).forEach(c => walk(c, acc)); return acc; };
render(doc);
const cards = elements.get("app").children;
const summary = cards.map(card => {
  const all = walk(card);
  const head = card.children[0];
  const note = card.children.find(c => c.className.split(/\s+/).includes("note"));
  const staleBody = card.children.find(c => c.className === "stale-body");
  const rows = all.filter(n => n.className.split(/\s+/).includes("row"));
  return {
    cardClass: card.className,
    updated: walk(head).find(n => n.className === "card-updated")?.textContent ?? null,
    plan: walk(head).find(n => n.className === "plan")?.textContent ?? null,
    chip: walk(head).find(n => /\bact-chip\b/.test(n.className))?.textContent ?? null,
    noteClass: note?.className ?? null,
    noteText: note?.textContent ?? null,
    hasStaleBody: Boolean(staleBody),
    bodyBalances: staleBody ? staleBody.children.filter(c => c.className === "kv").map(kv => kv.children.map(x => x.textContent)) : [],
    rows: rows.map(r => {
      const rAll = walk(r);
      const fill = rAll.find(n => n.tag === "i");
      return {
        rowClass: r.className,
        id: r.attrs["data-window-id"] ?? null,
        pct: rAll.find(n => n.className === "row-pct")?.textContent ?? null,
        fillClass: fill?.className ?? null,
        fillWidth: fill?.style.width ?? null,
        sub: rAll.find(n => n.className === "sub")?.textContent ?? null,
      };
    }),
    overlayCount: all.filter(n => n.className.split(/\s+/).some(c =>
      ["meter", "pace", "cut", "slot", "slot-pace", "stripe", "row-slots", "pool-hit"].includes(c))).length,
  };
});
console.log(JSON.stringify(summary));
"""


class LastKnownRenderTests(unittest.TestCase):
    def setUp(self):
        self.html = read(INDEX_HTML)
        self.script = self.html.split("<script>", 1)[1].split("</script>", 1)[0]

    def run_js(self, lang, mode):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        store = f'"paseo-usage-mode": "{mode}"' if mode else ""
        code = RENDER_HARNESS % {"lang": json.dumps(lang), "store": store, "script": self.script}
        proc = subprocess.run([node, "-"], input=code, capture_output=True, text=True, check=True)
        return json.loads(proc.stdout)

    def test_stale_card_css_rules_present(self):
        self.assertIn(".note.stale-note { color: var(--warning); }", self.html)
        self.assertIn(".stale-body {", self.html)
        self.assertIn(".stale-body .bar i { background: var(--dim); }", self.html)
        self.assertIn(".stale-body .row.reset-passed { opacity: 0.78; }", self.html)
        self.assertIn(".stale-body { border-top-color: CanvasText; }", self.html)

    def test_stale_card_rendering_ko_activity_and_paseo(self):
        for mode in ("paseo", "activity"):
            with self.subTest(mode=mode):
                cards = self.run_js("ko-KR", mode)
                c0, c1, c2 = cards

                # Cached unavailable card
                self.assertEqual(c0["cardClass"], "card stale-card")
                self.assertEqual(c0["updated"], "2시간 전")
                self.assertEqual(c0["plan"], "Pro")
                self.assertEqual(c0["noteClass"], "note stale-note")
                self.assertEqual(c0["noteText"], "사용량을 가져오지 못함 (expired)")
                self.assertTrue(c0["hasStaleBody"])
                self.assertEqual(c0["bodyBalances"], [["Credits", "5 남음"]])
                self.assertEqual(c0["overlayCount"], 0)
                if mode == "activity":
                    self.assertEqual(c0["chip"], "FG 1 · BG 0")
                else:
                    self.assertIsNone(c0["chip"])

                # Passed 5h window: reset-passed class, past-tense text (NOT "곧 재설정"), no tone class
                r5h, rwk = c0["rows"]
                self.assertEqual(r5h["rowClass"], "row reset-passed")
                self.assertEqual(r5h["pct"], "40% 남음")
                self.assertEqual(r5h["fillClass"], "")
                self.assertEqual(r5h["fillWidth"], "40%")
                self.assertTrue(r5h["sub"].startswith("재설정 시각 지남 · "), r5h["sub"])
                self.assertNotIn("곧 재설정", r5h["sub"])

                # Future weekly window: normal reset countdown, NO pace forecast, no tone class
                self.assertEqual(rwk["rowClass"], "row")
                self.assertEqual(rwk["pct"], "2% 남음")
                self.assertEqual(rwk["fillClass"], "")
                self.assertEqual(rwk["fillWidth"], "2%")
                self.assertIn("후 재설정", rwk["sub"])
                self.assertNotIn("한도에 도달", rwk["sub"])
                self.assertNotIn("소진했을 수 있음", rwk["sub"])

                # Unavailable card with NO cached data stays plain
                self.assertEqual(c1["cardClass"], "card")
                self.assertIsNone(c1["updated"])
                self.assertEqual(c1["noteClass"], "note")
                self.assertFalse(c1["hasStaleBody"])
                self.assertEqual(c1["rows"], [])

                # Defensive cached=true suppresses all activity overlays & tone
                self.assertEqual(c2["cardClass"], "card stale-card")
                self.assertTrue(c2["hasStaleBody"])
                self.assertEqual(c2["overlayCount"], 0)
                self.assertEqual(c2["rows"][0]["fillClass"], "")
                self.assertEqual(c2["rows"][1]["fillClass"], "")

    def test_stale_card_rendering_en(self):
        cards = self.run_js("en-US", "activity")
        c0 = cards[0]
        self.assertEqual(c0["updated"], "2h ago")
        self.assertEqual(c0["noteText"], "Usage unavailable (expired)")
        self.assertEqual(c0["chip"], "FG 1 · BG 0")
        self.assertEqual(c0["overlayCount"], 0)
        r5h, rwk = c0["rows"]
        self.assertTrue(r5h["sub"].startswith("Reset passed · "), r5h["sub"])
        self.assertNotIn("Resetting soon", r5h["sub"])
        self.assertIn("Resets in", rwk["sub"])
        self.assertNotIn("runs out", rwk["sub"])
        self.assertNotIn("Limit reached", rwk["sub"])


if __name__ == "__main__":
    unittest.main()
