// Optional local check with Playwright and Chromium. All requests are intercepted.
// SHOTS=dir writes screenshots of each locale/mode for visual review.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

const H = 3600000;
const iso = ms => new Date(ms).toISOString();

function doc(now) {
  const five = (id, label, used, resetIn) => ({id, label, usedPct: used, remainingPct: 100 - used,
    resetsAt: resetIn == null ? null : iso(now + resetIn), durationSeconds: 18000, tone: "ok"});
  const weekly = (id, label, used) => ({id, label, usedPct: used, remainingPct: 100 - used,
    resetsAt: iso(now + 50 * H), durationSeconds: 604800, tone: "ok"});
  return {generatedAt: iso(now), activity: {version: 2, sampledAt: iso(now)}, accounts: [
    {key: "claude", source: "claude", name: "Claude", plan: "Pro", status: "available", successfulAt: iso(now),
      activity: {running: 2, runningFg: 1, runningDetails: [
        {kind: "fg", count: 1, model: "claude-opus-5-5", thinking: "high"},
        {kind: "bg", count: 2, model: "claude-sonnet-5-5", thinking: "medium"},
      ], ruler: {status: "ok", confidence: "precise", fiveHourId: "five_hour", weeklyId: "weekly",
        slotPct: 10, slotLow: 9.6, slotHigh: 10.4,
        slot: {openedPct: 27, openedLow: 26.5, openedHigh: 27.5, basis: "measured"}}},
      windows: [five("five_hour", "Session", 30, 3 * H), weekly("weekly", "Weekly", 30)]},
    {key: "codex", source: "codex", name: "Codex", plan: "plus", status: "available", successfulAt: iso(now),
      activity: {running: 0, runningFg: 0, ruler: {status: "ok", confidence: "preliminary", fiveHourId: "five_hour", weeklyId: "weekly",
        slotPct: 10, slotLow: 4.762, slotHigh: 15.789,
        slot: {openedPct: 20, openedLow: 19.42, openedHigh: 20.5, basis: "measured"}}},
      windows: [five("five_hour", "5-hour", 20, 4 * H), weekly("weekly", "Weekly", 22)]},
    // Reversed AGY provider order (live shape): gemini-weekly, gemini-5h, 3p-weekly, 3p-5h
    {key: "antigravity", source: "antigravity", name: "Antigravity", status: "available", successfulAt: iso(now),
      activity: {running: 0, runningFg: 0, rulers: [
        {status: "ok", confidence: "precise", fiveHourId: "gemini-5h", weeklyId: "gemini-weekly",
         slotPct: 20, slotLow: 19.2, slotHigh: 20.8,
         slot: {openedPct: 12, openedLow: 11.5, openedHigh: 12.5, basis: "measured"}},
        {status: "unavailable", fiveHourId: "3p-5h", weeklyId: "3p-weekly"},
      ]},
      windows: [weekly("gemini-weekly", "Gemini · Weekly", 16), five("gemini-5h", "Gemini · 5h", 20, 4.5 * H),
                weekly("3p-weekly", "Claude and GPT · Weekly", 30), five("3p-5h", "Claude and GPT · 5h", 0, null)]},
  ]};
}

const AGY_ORDER = ["gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"];

// Compare the painted outline, gaps and fill, not just CSS distances.
async function checkPixelRows(browser, density) {
  const page = await browser.newPage({locale: "ko-KR", deviceScaleFactor: density,
    viewport: {width: 630, height: 960}});
  const data = doc(Date.now());
  await page.route("**/*", route => {
    const url = route.request().url();
    if (url.endsWith("/usage.json")) return route.fulfill({json: data});
    if (url.endsWith("/")) return route.fulfill({path: path.join(__dirname, "../server/index.html")});
    return route.abort();
  });
  await page.goto("https://dashboard.test/");
  await page.waitForSelector(".bar");
  await page.click("#modeActivity");
  for (const width of [630, 375]) {
    await page.setViewportSize({width, height: 960});
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const png = await page.screenshot({fullPage: true});
    const profiles = await page.evaluate(async src => {
      const img = new Image();
      img.src = src;
      await img.decode();
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0);
      const d = devicePixelRatio;
      return [...document.querySelectorAll(".slot-rem")].map(fill => {
        const rect = fill.getBoundingClientRect();
        const meter = fill.closest(".meter");
        const outline = meter.querySelector(".slot").getBoundingClientRect();
        const pace = meter.querySelector(".slot-pace")?.getBoundingClientRect();
        const candidates = [0.3, 0.7].map(f => rect.left + rect.width * f);
        const x = candidates.find(v => !pace || v < pace.left - 2 || v > pace.right + 2);
        if (!x) throw Error("No clear sample column");
        const rows = ctx.getImageData(Math.floor(x * d), Math.round(outline.top * d),
          1, Math.round(outline.height * d)).data;
        return Array.from(rows).filter((_, i) => i % 4 === 0);
      });
    }, "data:image/png;base64," + png.toString("base64"));
    assert.equal(profiles.length, 3);
    for (const profile of profiles) {
      const context = JSON.stringify({density, width, profiles});
      assert.deepEqual(profile, profiles[0], context);
      assert.deepEqual(profile, [...profile].reverse(), context);
      const fill = profile[Math.floor(profile.length / 2)];
      assert.equal(profile.filter(red => red === fill).length, Math.round(6 * density), context);
    }
  }
  await page.close();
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
      // native view: untouched (zero activity elements), AGY order normalized
      for (const sel of [".meter", ".cut", ".notch", ".pace", ".slot", ".slot-halo", ".slot-rem", ".slot-pace", ".stripe", ".row-slots", ".act-toggle", ".act-detail", ".act-chip"]) {
        assert.equal(await page.locator(sel).count(), 0, sel);
      }
      const agyCard = page.locator(".card").nth(2);
      assert.deepEqual(await agyCard.locator(".row").evaluateAll(els => els.map(e => e.getAttribute("data-window-id"))), AGY_ORDER);
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-native.png"), fullPage: true});

      // switch to Activity mode (default closed)
      await page.click("#modeActivity");
      assert.deepEqual(await agyCard.locator(".row").evaluateAll(els => els.map(e => e.getAttribute("data-window-id"))), AGY_ORDER);
      assert.equal(await page.locator(".pace").count(), 3);          // claude, codex, gemini-5h (3p-5h has no reset)
      assert.equal(await page.locator(".slot").count(), 3);          // claude, codex (prelim), antigravity gemini-weekly

      assert.equal(await page.locator(".row-slots").count(), 3);
      assert.equal(await page.locator(".slot-pace").count(), 3);     // projected 5h pace inside each active weekly slot
      assert.equal(await page.locator(".slot.prelim").count(), 1);
      assert.equal(await page.locator(".cut.prelim").count(), 7);
      assert.equal(await page.locator(".act-toggle").count(), 0);
      assert.equal(await page.locator(".pool-hit").count(), 7);
      assert.equal(await page.locator(".act-detail:visible").count(), 0);  // default closed
      // overlays stay inside the bar's box; nothing overflows the narrow viewport while closed
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const boxes = await page.evaluate(() => [...document.querySelectorAll(".slot, .pace, .slot-pace")].map(e => {
        const r = e.getBoundingClientRect(), m = e.parentElement.getBoundingClientRect();
        return [r.left >= m.left - 1.5, r.right <= m.right + 1.5];
      }));
      assert(boxes.every(([a, b]) => a && b), JSON.stringify(boxes));

      // open preliminary Codex weekly row via touch tap -> bounds 5-16 revealed, no 5h text or overflow
      const prelimToggle = page.locator(".card").nth(1).locator(".pool-hit").last();
      await prelimToggle.tap();
      assert.equal(await prelimToggle.getAttribute("aria-expanded"), "true");
      assert.equal(await page.locator(".act-detail:visible").count(), 1);
      const prelimText = await page.locator(".act-detail:visible").innerText();
      assert(/5–16/.test(prelimText), prelimText);
      assert(!/elapsed|경과|runs out|소진|도달/.test(prelimText), prelimText);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

      // open Claude 5h row -> only 5h elapsed shown (no weekly ratio)
      const claudeFive = page.locator(".card").nth(0).locator(".pool-hit").first();
      await claudeFive.tap();
      const claudeFiveText = await page.locator(".card").nth(0).locator(".act-detail:visible").innerText();
      assert(/40%/.test(claudeFiveText) && !/9\.6–10\.4/.test(claudeFiveText), claudeFiveText);

      // open & close Claude weekly row via keyboard (Enter / Space)
      const claudeToggle = page.locator(".card").nth(0).locator(".pool-hit").last();
      await claudeToggle.focus();
      await page.keyboard.press("Enter");
      assert.equal(await claudeToggle.getAttribute("aria-expanded"), "true");
      assert.equal(await page.locator(".act-detail:visible").count(), 1);
      const claudeDetail = await page.locator(".card").nth(0).locator(".act-detail:visible").innerText();
      assert(/9\.6–10\.4/.test(claudeDetail) && !/elapsed|경과/.test(claudeDetail), claudeDetail);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.keyboard.press("Space");
      assert.equal(await claudeToggle.getAttribute("aria-expanded"), "false");
      assert.equal(await page.locator(".act-detail:visible").count(), 0);

      await claudeToggle.press("Enter");
      await page.keyboard.press("Escape");
      assert.equal(await page.locator(".act-detail:visible").count(), 0);

      // open running model/thinking breakdown via the FG/BG chip without horizontal overflow
      const runBtn = page.locator(".card").nth(0).locator(".act-chip-btn");
      await runBtn.tap();
      assert.equal(await runBtn.getAttribute("aria-expanded"), "true");
      assert.equal(await page.locator(".act-detail:visible").count(), 1);
      const runText = await page.locator(".card").nth(0).locator(".card-head .act-detail:visible").innerText();
      assert(/claude-sonnet-5-5[\s\S]*medium[\s\S]*BG 2/.test(runText) && /claude-opus-5-5[\s\S]*high[\s\S]*FG 1/.test(runText), runText);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.keyboard.press("Escape");
      assert.equal(await runBtn.getAttribute("aria-expanded"), "false");
      assert.equal(await page.locator(".act-detail:visible").count(), 0);

      // zero-running card chip also opens an explanatory popup
      const idleRunBtn = page.locator(".card").nth(1).locator(".act-chip-btn");
      await idleRunBtn.tap();
      assert.equal(await idleRunBtn.getAttribute("aria-expanded"), "true");
      assert.match(await page.locator(".card").nth(1).locator(".card-head .act-detail:visible").innerText(), /No running agents|실행 중인 에이전트 없음/);
      await page.keyboard.press("Escape");
      assert.equal(await page.locator(".act-detail:visible").count(), 0);

      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-activity.png"), fullPage: true});
      await page.click("#modePaseo");
      assert.equal(await page.locator(".meter").count(), 0);
      assert.equal(await page.locator(".act-toggle").count(), 0);
      assert.deepEqual(await agyCard.locator(".row").evaluateAll(els => els.map(e => e.getAttribute("data-window-id"))), AGY_ORDER);
      // A 49-minute-old account still has an active published 5h reset.
      const stale = data.accounts[2];
      stale.successfulAt = iso(Date.now() - 49 * 60000);
      const expired = data.accounts[0];
      expired.windows[0].resetsAt = iso(Date.now() - 1000);
      data.accounts[1].windows[0].resetsAt = iso(Date.now() + 6 * H);
      await page.reload();
      await page.waitForSelector(".bar");
      await page.click("#modeActivity");
      assert.equal(await agyCard.locator('[data-window-id="gemini-5h"] .pace').count(), 1);
      assert.equal(await agyCard.locator('[data-window-id="3p-5h"] .pace').count(), 0);
      const gemWeek = agyCard.locator('[data-window-id="gemini-weekly"]');
      assert.ok(await gemWeek.locator(".cut").count() > 0);
      assert.equal(await gemWeek.locator(".row-slots").count(), 1);
      assert.equal(await gemWeek.locator(".slot-pace").count(), 1);
      assert.equal(await gemWeek.locator(".stripe").count(), 0);
      assert.equal(await page.locator(".pace").count(), 1); // no expired, missing or not-yet-started clocks
      // Same idle reading, with and without a clock. Keep counts inclusive.
      expired.windows[0] = { ...expired.windows[0], usedPct: 0, remainingPct: 100, resetsAt: null };
      delete expired.activity.ruler.slot;
      stale.windows[1] = { ...stale.windows[1], usedPct: 0, remainingPct: 100 };
      delete stale.activity.rulers[0].slot;
      await page.reload();
      await page.waitForSelector(".bar");
      await page.click("#modeActivity");
      const claude = page.locator(".card").first();
      assert.equal(await claude.locator(".slot").getAttribute("data-w"), "10");
      assert.equal(await claude.locator(".slot-pace, .stripe").count(), 0);
      assert.equal(await claude.locator(".slot-rem").getAttribute("data-w"), "10");
      const outlines = await page.locator(".slot").evaluateAll(nodes => nodes.map(node => {
        const css = getComputedStyle(node);
        const box = node.getBoundingClientRect();
        const bar = node.parentElement.querySelector(".bar").getBoundingClientRect();
        return [css.borderTopStyle, css.borderBottomStyle, css.borderColor,
                box.top < bar.top && box.bottom > bar.bottom];
      }));
      assert.equal(outlines.length, 3);
      for (const outline of outlines) {
        assert.deepEqual(outline, ["solid", "solid", outlines[0][2], true]);
      }
      assert.match(await claude.locator(".row-slots").innerText(), /^7\/10/);
      assert.equal(await gemWeek.locator(".slot-rem").getAttribute("data-w"), "20");
      assert.equal(await gemWeek.locator(".slot-pace").count(), 1);
      assert.equal(await gemWeek.locator(".stripe, .slot-preview").count(), 0);
      assert.match(await gemWeek.locator(".row-slots").innerText(), /^4\.2\/5/);
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-idle.png"), fullPage: true});
      stale.windows[1].resetsAt = iso(Date.now() - 1000);
      expired.windows[1] = { ...expired.windows[1], usedPct: 96, remainingPct: 4 };
      await page.reload();
      await page.waitForSelector(".bar");
      await page.click("#modeActivity");
      assert.equal(await gemWeek.locator(".slot-pace").count(), 0);
      assert.equal(await gemWeek.locator(".slot").count(), 1);
      assert.equal(await claude.locator(".slot").getAttribute("data-w"), "4");
      assert.equal(await claude.locator(".with-usable .row-pct").innerText(),
        locale === "ko-KR" ? "100% 남음 (≈40%)" : "100% left (≈40%)");

      // Same weekly balance, different rates. Only Gemini is constrained on AGY.
      Object.assign(data, doc(Date.now()));
      const [first, second, agy] = data.accounts;
      for (const account of data.accounts) {
        for (const w of account.windows) {
          if (w.durationSeconds === 604800) Object.assign(w, {usedPct: 96, remainingPct: 4});
        }
        for (const r of account.activity.rulers || [account.activity.ruler]) delete r.slot;
      }
      first.windows[1].resetsAt = iso(Date.now() + H);
      const refresh = async () => {
        await page.reload();
        await page.waitForSelector(".bar");
      };
      await refresh();
      assert.equal(await page.locator(".limited").count(), 3);
      const checkBalance = async (remaining, usable) => {
        const segments = await claude.locator(".limited").evaluate(bar => {
          const track = bar.getBoundingClientRect();
          return [...bar.children].map(el => {
            const rect = el.getBoundingClientRect();
            const pct = x => Math.round(100 * (x - track.left) / track.width);
            return [pct(rect.left), pct(rect.right), Number(getComputedStyle(el).opacity)];
          });
        });
        const expected = [[0, remaining, 0.72]];
        if (usable) expected.push([remaining - usable, remaining, 1]);
        assert.deepEqual(segments, expected);
      };
      await checkBalance(70, 40);
      const early = /주간 리셋 전까지|until weekly reset/;
      assert.doesNotMatch(await claude.locator(".row-top").first().innerText(), early);
      await claude.locator(".pool-hit").first().click();
      assert.match(await claude.locator(".act-detail:visible").innerText(), early);
      await claude.locator(".pool-hit").first().click();
      assert.match(await agyCard.locator('[data-window-id="gemini-5h"] .usable:visible').innerText(), /≈20%/);
      const preliminary = page.locator(".card").nth(1);
      assert.match(await preliminary.locator(".act-detail").first().textContent(), /25.3–80%/);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-limited.png"), fullPage: true});
      const longRow = agyCard.locator('[data-window-id="3p-5h"] .with-usable');
      agy.activity.rulers[1] = {...second.activity.ruler, fiveHourId: "3p-5h", weeklyId: "3p-weekly"};
      Object.assign(agy.windows[3], {usedPct: 20, remainingPct: 80, resetsAt: iso(Date.now() + H)});
      await refresh();
      const checkEmphasis = async () => {
        const left = locale === "ko-KR" ? "남음" : "left";
        assert.deepEqual(await page.locator(".with-usable .row-pct").allInnerTexts(),
          ["70% " + left + " (≈40%)", "80% " + left + " (≈40%)",
           "80% " + left + " (≈20%)", "80% " + left + " (≈40%)"]);
        const styles = await longRow.locator(".reported:visible, .usable:visible").evaluateAll(nodes =>
          nodes.map(node => {
            const style = getComputedStyle(node);
            return [style.color, style.fontSize];
          }));
        const original = await page.locator(".row-top:not(.with-usable) .row-pct").first().evaluate(node =>
          [getComputedStyle(node).color, getComputedStyle(node).fontSize]);
        assert.deepEqual(styles[0], original);
        assert.notEqual(styles[1][0], original[0]);
        assert.ok(parseFloat(styles[1][1]) < parseFloat(original[1]));
      };
      await checkEmphasis();
      assert.ok(await longRow.evaluate(row => row.offsetHeight <= 21 && row.scrollWidth <= row.clientWidth));
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-compact.png"), fullPage: true});
      await page.setViewportSize({width: 1280, height: 900});
      await checkEmphasis();
      await preliminary.locator(".pool-hit").first().click();
      assert.match(await preliminary.locator(".act-detail:visible").innerText(), /25.3–80%/);
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-desktop.png"), fullPage: true});
      await page.click("#modePaseo");
      assert.equal(await page.locator(".usable, .limited").count(), 0);
      await page.click("#modeActivity");
      // Spending 10pp of 5h costs 1pp weekly. The left boundary stays put.
      Object.assign(first.windows[0], {usedPct: 40, remainingPct: 60});
      Object.assign(first.windows[1], {usedPct: 97, remainingPct: 3});
      await refresh();
      await checkBalance(60, 30);
      first.successfulAt = iso(Date.now() - H);
      second.activity.ruler.fiveHourId = "wrong";
      agy.windows[0].resetsAt = iso(Date.now() - H);
      // A recent snapshot can carry an older provider reading for an idle AGY pool.
      agy.successfulAt = iso(Date.now() - H);
      Object.assign(agy.windows[3], {usedPct: 0, remainingPct: 100, resetsAt: null});
      Object.assign(agy.windows[2], {usedPct: 79.8, remainingPct: 20.2});
      Object.assign(agy.activity.rulers[1], {confidence: "precise", slotPct: 50, slotLow: 50, slotHigh: 50});
      await page.setViewportSize({width: 320, height: 900});
      await refresh();
      await checkBalance(60, 30);
      assert.equal(await page.locator(".limited").count(), 2);
      assert.equal(await longRow.locator(".row-pct").innerText(),
        locale === "ko-KR" ? "100% 남음 (≈40.4%)" : "100% left (≈40.4%)");
      const idleRow = agyCard.locator('[data-window-id="3p-5h"]');
      assert.equal(await idleRow.locator(".pace").count(), 0);
      assert.ok(await idleRow.locator(".limited").evaluate(bar => {
        const track = bar.getBoundingClientRect();
        const fill = bar.querySelector(".slot-rem").getBoundingClientRect();
        return Math.abs(fill.width - track.width * .404) < 1 && Math.abs(fill.right - track.right) < 1 &&
          fill.height === track.height && fill.top === track.top;
      }));
      if (process.env.SHOTS) await page.screenshot({path: path.join(process.env.SHOTS, locale + "-idle-limit.png"), fullPage: true});
      data.generatedAt = iso(Date.now() - H);
      await refresh();
      assert.equal(await page.locator(".limited").count(), 0);
      first.successfulAt = iso(Date.now());
      first.windows[1].remainingPct = 0;
      first.windows[1].usedPct = 100;
      await refresh();
      await checkBalance(60, 0);
      await page.close();
    }
    for (const d of [1, 1.25, 1.5, 2]) await checkPixelRows(browser, d);
    console.log("browser checks ok");
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exit(1); });
