// Browser smoke test of the dashboard (CI): opens every tab, section and chart view of a synthetic data package
// (tools/site_smoke_data.py) on a desktop, a phone and a small (320px) phone screen, and fails on any JavaScript error, an empty view,
// or a page wider than the screen.   node tools/site_smoke.js SITE_DIR
// The same check against the live site (daily, from the private ops repository):  node tools/site_smoke.js https://beesells.xyz/
const http = require("http"), fs = require("fs"), path = require("path");
const { chromium } = require("playwright");
const arg = process.argv[2] || "site", LIVE = /^https:\/\//.test(arg);
const dir = LIVE ? "" : path.resolve(arg);
const TYPES = { ".html": "text/html", ".json": "application/json", ".js": "text/javascript" };
const server = http.createServer((q, r) => { const u = decodeURIComponent(q.url.split("?")[0]); const f = path.join(dir, u === "/" ? "index.html" : u);
  if (!f.startsWith(dir) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) { r.writeHead(404); return r.end(); }
  r.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" }); fs.createReadStream(f).pipe(r); });
const ROUTES = ["overview", "plans", "world", "coins", "ma", "stf", "stf/1h", "stf/4h", "stf/1d", "stf/stocks-15m", "stf/stocks-1h", "stf/stocks-4h", "stf/stocks-1d", "highlights", "highlights/setups", "highlights/board", "highlights/shortlist", "highlights/calls", "highlights/breakouts", "highlights/patterns", "highlights/cups", "highlights/doubles", "highlights/moves",
  "highlights/ideas", "highlights/channels", "highlights/bots", "bot", "mmbee", "mmbee/bots", "mmbee/live", "mmbee/livu", "mmbee/backtest", "bot/each", "bot/record", "bot/fade", "signals", "signals/library", "screener", "watchlist",
  "strategies", "listings", "stocks", "stocks/basket", "stocks/onchain", "stocks/binance", "pair/NVDABUSDT/1d", "lab", "pair/BTCUSDT/1d", "pair/BTCUSDT/1w", "pair/BTCUSDT/1M", "pair/BTCUSDT/4h", "pair/BTCUSDT/1h", "pair/ZIGUSDT/1d", "me",
  "top50", "record", "library", "shortlist"];
(async () => {
  if (!LIVE) await new Promise(ok => server.listen(0, "127.0.0.1", ok));
  const base = LIVE ? arg.replace(/\/?$/, "/") + "?smoke=" + Date.now() : "http://127.0.0.1:" + server.address().port + "/";
  const b = await chromium.launch(); const fails = [];
  for (const vp of [{ width: 1300, height: 900, n: "desktop" }, { width: 390, height: 844, n: "phone" }, { width: 320, height: 640, n: "phone320" }]) {
    const p = await b.newPage({ viewport: vp }); let errs = [];
    p.on("pageerror", e => errs.push("pageerror: " + e.message));
    p.on("console", m => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errs.push("console: " + m.text()); });
    if (LIVE) await p.addInitScript(() => { try { localStorage.setItem("guest", "1"); } catch (e) {} });   // skip the welcome screen
    await p.goto(base + "#overview", { waitUntil: "networkidle" }); await p.waitForTimeout(LIVE ? 2500 : 800);
    // errors while the page loads (a script that fails to parse stops everything) and a page that never started
    const booted = await p.evaluate(() => { const t = document.querySelector("#freshText"); return !!t && t.textContent.trim() !== "Loading data…"; });
    if (errs.length || !booted) { const why = errs.concat(booted ? [] : ["the page script never ran (still Loading data…)"]).join(" | ");
      console.log(`${vp.n.padEnd(8)} page load                 FAIL ${why}`); fails.push(`${vp.n} page load: ${why}`); }
    for (const r of ROUTES) {
      errs = [];
      await p.evaluate(h => { location.hash = h; }, r); await p.waitForTimeout((r.startsWith("pair") ? 900 : 450) * (LIVE ? 2 : 1));
      const st = await p.evaluate(() => { const v = [...document.querySelectorAll("section.view")].filter(s => !s.hidden);
        const cut = [document.querySelector('header nav.tabs a[aria-current="page"]'), document.querySelector('#gNav a[aria-current="page"]')].filter(a => a && !a.hidden && !a.parentElement.hidden)
          .filter(a => { const r = a.getBoundingClientRect(), n = a.parentElement.getBoundingClientRect(); return r.left < n.left - 1 || r.right > n.right + 1; }).map(a => a.textContent.trim());
        return { views: v.length, text: v[0] ? v[0].innerText.trim().length : 0, over: document.documentElement.scrollWidth - window.innerWidth, cut }; });
      const bad = [...errs];
      if (vp.n === "phone" && r.startsWith("pair/")) {   // small links a thumb must hit (e.g. "draw" on the chart's trend boxes)
        const tiny = await p.evaluate(() => [...document.querySelectorAll(".pair-trend .label a")].filter(a => { const b = a.getBoundingClientRect(); return b.width && (b.height < 24 || b.width < 24); }).length);
        if (tiny) bad.push(`${tiny} link(s) smaller than a 24px tap target`); }
      if (vp.n === "phone") {   // section toggles and standalone "›" links (e.g. "All trade ideas ›", "Trade ›") need a 24px-tall tap target too
        const short = await p.evaluate(() => { const v = [...document.querySelectorAll("section.view")].find(s => !s.hidden); if (!v) return [];
          return [...v.querySelectorAll("summary, a.ov-link, a.oc-go")].filter(e => { const b = e.getBoundingClientRect(); return b.width && b.height < 24; }).map(e => e.textContent.trim().slice(0, 30)); });
        if (short.length) bad.push(`${short.length} toggle/link(s) under 24px tall: ${short.slice(0, 3).join(", ")}`); }
      if (st.views !== 1) bad.push(`${st.views} views visible`); if (st.text < 40) bad.push("view is empty"); if (st.over > 2) bad.push(`page ${st.over}px wider than the screen`); if (st.cut.length) bad.push(`current tab/pill cut off: ${st.cut.join(", ")}`);
      console.log(`${vp.n.padEnd(8)} #${r.padEnd(24)} ${bad.length ? "FAIL " + bad.join(" | ") : "ok"}`);
      if (bad.length) fails.push(`${vp.n} #${r}: ${bad.join(" | ")}`);
    }
    await p.close();
  }
  await b.close(); if (!LIVE) server.close();
  if (fails.length) { console.error(`\n${fails.length} problem(s):\n` + fails.join("\n")); process.exit(1); }
  console.log("\nsite smoke test passed");
})().catch(e => { console.error(e); process.exit(1); });
