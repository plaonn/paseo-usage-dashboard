// Optional local check with Playwright and Chromium. All requests are intercepted.
// SHOTS=dir writes screenshots of each locale/mode for visual review.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const H = 3600000;
const iso = ms => new Date(ms).toISOString();

function doc(now) {
  const five = (id, used, resetIn) => ({id, label: id, usedPct: used, remainingPct: 100 - used,
    resetsAt: resetIn == null ? null : iso(now + resetIn), durationSeconds: 18000, tone: "ok"});
  const weekly = (id, used) => ({id, label: id, usedPct: used, remainingPct: 100 - used,
    resetsAt: iso(now + 50 * H), durationSeconds: 604800, tone: "ok"});
  return {generatedAt: iso(now), activity: {version: 2, sampledAt: iso(now)}, accounts: [
    {key: "claude", name: "Claude", plan: "Pro", status: "available", successfulAt: iso(now),
      activity: {running: 2, ruler: {status: "ok", fiveHourId: "five_hour", weeklyId: "weekly",
        slotPct: 10, slotLow: 9.6, slotHigh: 10.4,
        slot: {openedPct: 27, openedLow: 26.5, openedHigh: 27.5, basis: "measured"}}},
      windows: [five("five_hour", 30, 3 * H), weekly("weekly", 30)]},
    {key: "codex", name: "Codex", plan: "plus", status: "available", successfulAt: iso(now),
      activity: {running: 0, ruler: {status: "insufficient"}},
      windows: [five("five_hour", 100, 1 * H), weekly("weekly", 21)]},
    {key: "antigravity", name: "Antigravity", status: "available", successfulAt: iso(now),
      activity: {running: 0, rulers: [
        {status: "ok", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly",
         slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
         slot: {openedPct: 12, openedLow: 11.5, openedHigh: 12.5, basis: "measured"}},
        {status: "unavailable", fiveHourId: "3p-5h", weeklyId: "3p-weekly"},
      ]},
      windows: [weekly("gemini-weekly", 16), five("gemini-5h", 20, 4.5 * H),
                weekly("3p-weekly", 30), five("3p-5h", 0, null)]},
  ]};
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM});
  try {
    for (const locale of ["ko-KR", "en-US"]) {
      const page = await browser.newPage({locale, viewport: {width: 320, height: 900},
        hasTouch: true, reducedMotion: "reduce"});
      const data = doc(Date.now());
      await page.route("**/*", route => {
        const url = route.request().url();
        if (url.endsWith("/usage.json")) return route.fulfill({json: data});
        if (url.endsWith("/")) return route.fulfill({path: path.join(__dirname, "../server/index.html")});
        return route.abort();
      });
      await page.goto("https://dashboard.test/");
      await page.waitForSelector(".bar");
      // native view: untouched
      for (const sel of [".meter", ".cut", ".pace", ".slot", ".stripe", ".act-sub", ".act-chip"]) {
        assert.equal(await page.locator(sel).count(), 0, sel);
      }
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-native.png"), fullPage: true});
      await page.click("#modeActivity");
      assert.equal(await page.locator(".pace").count(), 3);          // claude, codex, gemini-5h (3p-5h has no reset)
      assert.equal(await page.locator(".slot").count(), 2);          // claude weekly + antigravity gemini-weekly
      assert.equal(await page.locator(".stripe").count(), 2);
      assert.equal(await page.locator(".cut").count(), 15);          // 10 on claude + 5 on antigravity gemini-weekly
      assert.deepEqual(await page.locator(".stripe").evaluateAll(els => els.map(e => e.style.width)), ["3%", "4%"]);
      const subs = await page.locator(".act-sub").allInnerTexts();
      assert(subs.some(t => /10/.test(t) && /(5h|5시간)/.test(t)), subs.join("\n"));
      assert(subs.some(t => /20/.test(t) && /(5h|5시간)/.test(t)), subs.join("\n"));
      // overlays stay inside the bar's box; nothing overflows the narrow viewport
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const boxes = await page.evaluate(() => [...document.querySelectorAll(".slot, .pace")].map(e => {
        const r = e.getBoundingClientRect(), m = e.parentElement.getBoundingClientRect();
        return [r.left >= m.left - 1.5, r.right <= m.right + 1.5];
      }));
      assert(boxes.every(([a, b]) => a && b), JSON.stringify(boxes));
      for (const t of subs) assert(!/runs out|소진|도달/.test(t), t);  // no exhaustion-time claims
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-activity.png"), fullPage: true});
      await page.click("#modePaseo");
      assert.equal(await page.locator(".meter").count(), 0);
      await page.close();
    }
    console.log("browser checks ok");
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exit(1); });
