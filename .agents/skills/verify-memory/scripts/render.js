#!/usr/bin/env node
/**
 * Render one memory graph HTML file in headless Chromium and screenshot it.
 *
 * Usage: node render.js <graph.html> <screenshot.png>
 *
 * Prints one JSON line: the page's counts text, the requests that failed and
 * the page errors. Exits 1 when the page never leaves `loading…` or throws.
 * Needs Playwright with its Chromium (`require('playwright')` must resolve).
 */
const path = require("node:path");
const { chromium } = require("playwright");

const LOADING = "loading…";
const TIMEOUT_MS = 20000;

async function main() {
  const [html, png] = process.argv.slice(2);
  if (!html || !png) {
    console.error("Usage: node render.js <graph.html> <screenshot.png>");
    process.exit(2);
  }
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const failedRequests = [];
  const pageErrors = [];
  page.on("requestfailed", (request) => failedRequests.push(request.url()));
  page.on("pageerror", (error) => pageErrors.push(String(error)));
  await page.goto(`file://${path.resolve(html)}`);
  const rendered = await page
    .waitForFunction(
      (loading) => document.querySelector("#counts")?.textContent.trim() !== loading,
      LOADING,
      { timeout: TIMEOUT_MS },
    )
    .then(() => true, () => false);
  await page.waitForTimeout(1500);
  const counts = await page.locator("#counts").textContent();
  await page.screenshot({ path: png });
  await browser.close();
  const ok = rendered && pageErrors.length === 0;
  console.log(JSON.stringify({ ok, counts, failedRequests, pageErrors, screenshot: png }));
  process.exit(ok ? 0 : 1);
}

main();
