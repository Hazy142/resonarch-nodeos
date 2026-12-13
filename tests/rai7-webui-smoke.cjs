/* Real browser + real Python service. Dev-only Playwright; no target dependency.
 * NODE_PATH=.../node_modules node tests/rai7-webui-smoke.cjs
 * Uses installed Google Chrome, or CHROME_BIN. No GPU or service actions.
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const review = path.join(root, "out", "review");

async function unusedPort() {
  const socket = net.createServer();
  await new Promise((resolve, reject) => {
    socket.once("error", reject);
    socket.listen(0, "127.0.0.1", resolve);
  });
  const port = socket.address().port;
  await new Promise((resolve) => socket.close(resolve));
  return port;
}

async function main() {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "rai7-webui-"));
  const workspace = path.join(temporary, "workspace");
  const state = path.join(temporary, "state");
  fs.mkdirSync(workspace);
  fs.cpSync(path.join(root, "examples", "hello-rai7"), path.join(workspace, "hello-rai7"), { recursive: true });
  fs.mkdirSync(review, { recursive: true });
  const port = await unusedPort();
  const server = spawn(process.env.PYTHON_BIN || "/usr/bin/python3", ["-m", "rai7.web", "--workspace", workspace, "--port", String(port)],
    { cwd: root, env: { ...process.env, PYTHONPATH: root, XDG_STATE_HOME: state }, stdio: ["ignore", "pipe", "pipe"] });
  let browser;
  let serverErrors = "";
  server.stderr.on("data", (value) => { serverErrors = (serverErrors + value).slice(-6000); });
  try {
    await new Promise((resolve, reject) => {
      const deadline = setTimeout(() => reject(new Error("Webserver startup timed out")), 12000);
      server.once("error", (error) => { clearTimeout(deadline); reject(error); });
      server.once("exit", (code) => { clearTimeout(deadline); reject(new Error(`Webserver exited ${code}: ${serverErrors}`)); });
      server.stdout.on("data", (data) => {
        if (String(data).includes("rAi7 Fernkonsole:")) { clearTimeout(deadline); resolve(); }
      });
    });
    const token = fs.readFileSync(path.join(state, "rai7", "web-token"), "utf8").trim();
    const launch = { headless: true, args: ["--disable-gpu", "--disable-dev-shm-usage"] };
    if (process.env.CHROME_BIN) launch.executablePath = process.env.CHROME_BIN;
    else launch.channel = "chrome";
    browser = await chromium.launch(launch);
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const pageErrors = [], violations = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && /content.security.policy|refused to (execute|apply|connect)/i.test(message.text())) violations.push(message.text());
    });
    await page.goto(`http://127.0.0.1:${port}`, { waitUntil: "domcontentloaded" });
    assert.match(await page.title(), /rAi7/);
    assert.equal(await page.locator("#login").isVisible(), true);
    await page.locator("#token").fill(token);
    await page.locator("#connect-button").click();
    await page.locator("#app").waitFor({ state: "visible", timeout: 12000 });
    await page.waitForFunction(() => document.getElementById("cpu-detail").textContent.includes("logische Kerne"));
    await page.waitForFunction(() => document.getElementById("cpu-line").getAttribute("points").trim().split(" ").length >= 2, null, { timeout: 12000 });
    assert.equal(await page.locator("#token").inputValue(), "");
    assert.equal(await page.evaluate(() => location.search), "");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true);
    await page.screenshot({ path: path.join(review, "rai7-web-overview.png"), fullPage: true });

    for (const section of ["jobs", "network", "files", "services", "logs", "overview"]) {
      await page.locator(`[data-page="${section}"]`).click();
      assert.equal(await page.locator(`#page-${section}`).isVisible(), true);
    }
    await page.locator('[data-page="network"]').click();
    await page.waitForFunction(() => !document.getElementById("remote-readiness").textContent.includes("geprüft"));
    await page.screenshot({ path: path.join(review, "rai7-web-network.png"), fullPage: true });

    await page.locator('[data-page="files"]').click();
    const exampleRow = page.locator("#file-rows tr").filter({ hasText: "hello-rai7" });
    await exampleRow.getByRole("button", { name: "Öffnen →", exact: true }).click();
    await page.locator("#file-rows tr").filter({ hasText: "CMakeLists.txt" }).getByRole("button", { name: "Vorschau", exact: true }).click();
    await page.waitForFunction(() => document.getElementById("file-preview").textContent.includes("cmake_minimum_required"));
    await page.locator("#use-project").click();
    assert.equal(await page.locator("#project").inputValue(), "hello-rai7");
    await page.locator("#recipe").selectOption("python-tests");
    await page.locator("#timeout").fill("20");
    await page.locator("#start-job").click();
    await page.waitForFunction(() => document.getElementById("job-rows").textContent.includes("Bestanden"), null, { timeout: 25000 });
    await page.waitForFunction(() => /\bOK\b/.test(document.getElementById("job-output").textContent), null, { timeout: 10000 });
    assert.match(await page.locator("#job-output").textContent(), /Ran \d+ tests?/);
    await page.screenshot({ path: path.join(review, "rai7-web-testworkshop.png"), fullPage: true });

    const downloadPromise = page.waitForEvent("download");
    await page.locator('[data-page="overview"]').click();
    await page.locator("#export-report").click();
    const download = await downloadPromise;
    const reportPath = path.join(temporary, "report.json");
    await download.saveAs(reportPath);
    const report = JSON.parse(fs.readFileSync(reportPath, "utf8"));
    assert.equal(report.schema, "resonarch.rai7.report.v1");
    assert.equal(report.system.gpu.automatic_tests, false);

    await page.setViewportSize({ width: 390, height: 844 });
    if (await page.locator("#notice").isVisible()) await page.locator("#dismiss-notice").click();
    await page.locator("#page-title").click();
    await page.screenshot({ path: path.join(review, "rai7-web-mobile.png"), fullPage: true });
    for (const section of ["overview", "jobs", "network", "files", "services", "logs"]) {
      await page.locator(`[data-page="${section}"]`).click();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true, `${section} must not overflow mobile viewport`);
    }
    await page.locator("#logout-mobile").click();
    assert.equal(await page.locator("#login").isVisible(), true);
    assert.equal(await page.evaluate(() => sessionStorage.getItem("rai7-console-token")), null);
    assert.deepEqual(pageErrors, [], "browser must have no uncaught JavaScript errors");
    assert.deepEqual(violations, [], "browser must have no CSP violations");
    console.log("rAi7 web UI: real login, six views, file preview, Python test, report download, mobile layout and logout PASS");
    console.log(`Screenshots: ${review}`);
  } finally {
    if (browser) await browser.close();
    server.kill("SIGTERM");
    await new Promise((resolve) => {
      if (server.exitCode !== null) resolve();
      else { server.once("exit", resolve); setTimeout(resolve, 2000).unref(); }
    });
    fs.rmSync(temporary, { recursive: true, force: true });
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
