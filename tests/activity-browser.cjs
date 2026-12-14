// Optional local check with Playwright and Chromium. All requests are intercepted.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM});
  try {
    for (const locale of ["ko-KR", "en-US"]) {
      const page = await browser.newPage({locale, viewport: {width: 320, height: 640},
        hasTouch: true, reducedMotion: "reduce"});
      const now = new Date().toISOString();
      const windows = [5, 0, -1, 21, null, 2].map((delta15m, i) => ({
        id: String(i), status: "ok", estimated: true, delta15m
      }));
      const doc = {generatedAt: now, activity: {sampledAt: now, deltaMinutes: 15},
        accounts: [{key: "test", name: "Test", status: "available", observedAt: now,
          activity: {running: 2, windows}, windows: windows.map(({id}) => ({
            id, usedPct: 20, resetsAt: new Date(Date.now() + (id === "5" ? -1 : 1) * 3600000).toISOString()
          }))}]};
      await page.route("**/*", route => {
        const url = route.request().url();
        if (url.endsWith("/usage.json")) return route.fulfill({json: doc});
        if (url.endsWith("/")) return route.fulfill({path: path.join(__dirname, "../server/index.html")});
        return route.abort();
      });
      await page.goto("https://dashboard.test/");
      await page.waitForSelector(".bar");
      assert.equal(await page.locator(".stripe").count(), 0);
      await page.click("#modeActivity");
      const tip = page.locator(".recent-tip"), button = page.locator(".recent");
      assert.equal(await button.count(), 1);
      assert.equal(await tip.isVisible(), false);
      assert.equal(await page.locator(".bar:visible").count(), 6);
      assert.equal(await page.locator(".stripe").evaluate(e => e.style.width), "5%");
      await button.tap();
      assert.equal(await tip.innerText(), locale === "ko-KR" ? "15분 약 5%p · 추정" : "15m ≈5pp · estimated");
      assert(await tip.isVisible());
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.keyboard.press("Escape");
      assert(!await tip.isVisible());
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Tab");
      assert(await tip.isVisible());
      await page.close();
    }
  } finally { await browser.close(); }
})();
