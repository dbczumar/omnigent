#!/usr/bin/env node
/**
 * Standalone headless Playwright/Chromium verifier for Pillar 5 browser layouts.
 *
 * Drives either a live app URL (--url / OMNI_E2E_BASE_URL) or a local
 * `vite preview` server (--preview), captures desktop (1440x900) and phone
 * (390x844) screenshots, and emits a JSON report of horizontal overflow and
 * phone tap-target height (>= 44px) measurements.
 */

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import http from "node:http";
import https from "node:https";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = resolve(SCRIPT_DIR, "..");

const DESKTOP_VIEWPORT = { width: 1440, height: 900 };
const PHONE_VIEWPORT = { width: 390, height: 844 };
const MIN_PHONE_TAP_HEIGHT = 44;

function printUsage() {
  console.log(`Usage: node scripts/verify-pillar5-browser.mjs [options]

Options:
  --url <url>               Live app base URL (default: env OMNI_E2E_BASE_URL)
  --preview                 Spawn local 'vite preview' server
  --port <port>             Port for local vite preview (default: 4173)
  --shot-dir <dir>          Directory for PNG screenshots (default: env OMNI_E2E_SHOT_DIR)
  --report <file>           Write JSON report to file in addition to stdout
  --executable-path <path>  Optional Chromium/Chrome binary path
  --strict                  Exit non-zero if any overflow or <44px violation is found
  -h, --help                Show this help message
`);
}

function parseArgs(argv) {
  const opts = {
    url: process.env.OMNI_E2E_BASE_URL?.trim() || "",
    preview: false,
    port: 4173,
    shotDir: process.env.OMNI_E2E_SHOT_DIR?.trim() || "",
    reportPath: "",
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?.trim() || "",
    strict: false,
    help: false,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "-h" || arg === "--help") {
      opts.help = true;
    } else if (arg === "--preview") {
      opts.preview = true;
    } else if (arg === "--strict") {
      opts.strict = true;
    } else if (arg === "--url" && argv[i + 1]) {
      opts.url = argv[++i];
    } else if (arg === "--port" && argv[i + 1]) {
      opts.port = Number.parseInt(argv[++i], 10);
      if (!Number.isFinite(opts.port) || opts.port <= 0) {
        throw new Error(`Invalid --port value: ${argv[i]}`);
      }
    } else if (arg === "--shot-dir" && argv[i + 1]) {
      opts.shotDir = argv[++i];
    } else if (arg === "--report" && argv[i + 1]) {
      opts.reportPath = argv[++i];
    } else if (arg === "--executable-path" && argv[i + 1]) {
      opts.executablePath = argv[++i];
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }

  if (!opts.url) {
    opts.preview = true;
  }
  return opts;
}

function probeHttp(url) {
  return new Promise((resolveProbe) => {
    const mod = url.startsWith("https:") ? https : http;
    const req = mod.get(url, (res) => {
      res.resume();
      resolveProbe((res.statusCode ?? 500) < 500);
    });
    req.on("error", () => resolveProbe(false));
    req.setTimeout(1500, () => {
      req.destroy();
      resolveProbe(false);
    });
  });
}

function delay(ms) {
  return new Promise((resolveDelay) => {
    setTimeout(resolveDelay, ms);
  });
}

async function waitForServer(url, timeoutMs = 20_000, deadline = Date.now() + timeoutMs) {
  if (await probeHttp(url)) return;
  if (Date.now() >= deadline) {
    throw new Error(`Timed out waiting for server at ${url}`);
  }
  await delay(250);
  await waitForServer(url, timeoutMs, deadline);
}

async function startVitePreview(port) {
  const viteBin = resolve(WEB_ROOT, "node_modules/.bin/vite");
  const child = spawn(
    viteBin,
    ["preview", "--host", "127.0.0.1", "--port", String(port), "--strictPort"],
    {
      cwd: WEB_ROOT,
      stdio: ["ignore", "pipe", "pipe"],
    },
  );

  let stderrBuf = "";
  child.stderr?.on("data", (chunk) => {
    stderrBuf += String(chunk);
  });

  const url = `http://127.0.0.1:${port}`;
  try {
    await waitForServer(url);
  } catch (err) {
    child.kill("SIGTERM");
    throw new Error(
      `Failed to start vite preview on ${url}: ${err instanceof Error ? err.message : String(err)}\n${stderrBuf}`,
      { cause: err },
    );
  }

  return {
    url,
    stop: async () => {
      if (child.killed || child.exitCode !== null) return;
      child.kill("SIGTERM");
      await new Promise((resolveExit) => {
        const timer = setTimeout(() => {
          child.kill("SIGKILL");
          resolveExit();
        }, 3000);
        child.once("exit", () => {
          clearTimeout(timer);
          resolveExit();
        });
      });
    },
  };
}

async function tryImportPlaywright(pkg) {
  try {
    const mod = await import(pkg);
    return mod?.chromium ? mod : null;
  } catch {
    return null;
  }
}

async function loadPlaywright() {
  const candidates = await Promise.all([
    tryImportPlaywright("playwright"),
    tryImportPlaywright("@playwright/test"),
  ]);
  const found = candidates.find(Boolean);
  if (found) return found;

  const electronPkgPath = resolve(WEB_ROOT, "electron/package.json");
  if (existsSync(electronPkgPath)) {
    try {
      const req = createRequire(electronPkgPath);
      const mod = req("playwright");
      if (mod?.chromium) return mod;
    } catch {
      // Fall through to error.
    }
  }

  throw new Error(
    "Playwright is not installed. Install 'playwright' or '@playwright/test' (or run 'pnpm install' in web/electron).",
  );
}

function resolveExecutablePath(explicitPath) {
  if (explicitPath) return explicitPath;
  const candidates = ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return undefined;
}

async function saveShot(page, shotDir, name) {
  if (!shotDir) return null;
  await mkdir(shotDir, { recursive: true });
  const filePath = join(shotDir, `${name}.png`);
  await page.screenshot({ path: filePath, fullPage: false });
  return filePath;
}

async function ensureSidebarOpen(page) {
  const nav = page.locator('[data-testid="sidebar-primary-nav"]');
  if (await nav.isVisible().catch(() => false)) return true;
  const openBtn = page.getByRole("button", { name: /Open sidebar/i }).first();
  if (await openBtn.isVisible().catch(() => false)) {
    await openBtn.click();
    await nav.waitFor({ state: "visible", timeout: 5000 }).catch(() => undefined);
    return nav.isVisible().catch(() => false);
  }
  return false;
}

async function measureOverflow(page, viewportWidth) {
  const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  return {
    viewportWidth,
    scrollWidth,
    overflowPx: Math.max(0, scrollWidth - viewportWidth),
    ok: scrollWidth <= viewportWidth,
  };
}

async function measureTapTargets(page, rootSelector, itemSelector) {
  const items = await page.evaluate(
    ({ rootSel, itemSel }) => {
      const root = rootSel ? document.querySelector(rootSel) : document.body;
      if (!root) return [];
      const nodes = Array.from(root.querySelectorAll(itemSel));
      const measured = [];
      for (const node of nodes) {
        if (!(node instanceof HTMLElement)) continue;
        const style = window.getComputedStyle(node);
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
          continue;
        }
        const rect = node.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        const label =
          node.getAttribute("aria-label")?.trim() ||
          node.innerText?.trim().replace(/\s+/g, " ") ||
          node.tagName.toLowerCase();
        measured.push({
          label,
          tag: node.tagName.toLowerCase(),
          role: node.getAttribute("role"),
          testId: node.getAttribute("data-testid"),
          width: Math.round(rect.width * 100) / 100,
          height: Math.round(rect.height * 100) / 100,
        });
      }
      return measured;
    },
    { rootSel: rootSelector, itemSel: itemSelector },
  );

  const violations = items.filter((item) => item.height < MIN_PHONE_TAP_HEIGHT);
  const minHeightPx = items.length > 0 ? Math.min(...items.map((item) => item.height)) : null;

  return {
    total: items.length,
    passing: items.length - violations.length,
    minHeightPx,
    ok: items.length > 0 && violations.length === 0,
    violations,
  };
}

async function auditViewport(browser, baseUrl, viewport, shotDir) {
  const isPhone = viewport.width <= PHONE_VIEWPORT.width;
  const label = isPhone ? "phone" : "desktop";
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();

  const pages = {};
  const screenshots = {};

  try {
    // 1. Global Tasks (/inbox)
    await page.goto(`${baseUrl}/inbox`, { waitUntil: "networkidle", timeout: 20_000 }).catch(() => {
      // Fallback if SPA keeps a streaming connection open.
    });
    await page.waitForTimeout(400);

    const tasksOverflow = await measureOverflow(page, viewport.width);
    const tasksTap = isPhone
      ? await measureTapTargets(
          page,
          null,
          '[role="tablist"] [role="tab"], [data-testid="global-tasks-new"], [data-testid="global-tasks-goal-filter"]',
        )
      : null;
    pages.globalTasks = { overflow: tasksOverflow, tapTargets: tasksTap };
    const tasksShot = await saveShot(page, shotDir, `global-tasks-${label}`);
    if (tasksShot) screenshots.globalTasks = tasksShot;

    // 2. Global Goals (/inbox?tab=goals)
    await page
      .goto(`${baseUrl}/inbox?tab=goals`, { waitUntil: "domcontentloaded", timeout: 20_000 })
      .catch(() => undefined);
    await page.waitForTimeout(400);

    const goalsOverflow = await measureOverflow(page, viewport.width);
    const goalsTap = isPhone
      ? await measureTapTargets(page, null, '[role="tablist"] [role="tab"], main button')
      : null;
    pages.globalGoals = { overflow: goalsOverflow, tapTargets: goalsTap };
    const goalsShot = await saveShot(page, shotDir, `global-goals-${label}`);
    if (goalsShot) screenshots.globalGoals = goalsShot;

    // 3. Automations (/tasks)
    await page
      .goto(`${baseUrl}/tasks`, { waitUntil: "domcontentloaded", timeout: 20_000 })
      .catch(() => undefined);
    await page.waitForTimeout(400);

    const automationsOverflow = await measureOverflow(page, viewport.width);
    const automationsTap = isPhone
      ? await measureTapTargets(page, null, '[role="tablist"] [role="tab"], button')
      : null;
    pages.automations = { overflow: automationsOverflow, tapTargets: automationsTap };
    const automationsShot = await saveShot(page, shotDir, `automations-${label}`);
    if (automationsShot) screenshots.automations = automationsShot;

    // 4. Sidebar drawer (on phone, explicitly open it)
    const sidebarOpened = await ensureSidebarOpen(page);
    await page.waitForTimeout(250);
    const sidebarOverflow = await measureOverflow(page, viewport.width);
    const sidebarTap = isPhone
      ? sidebarOpened
        ? await measureTapTargets(page, '[data-testid="sidebar-primary-nav"]', "a, button")
        : {
            total: 0,
            passing: 0,
            minHeightPx: null,
            ok: false,
            violations: [{ label: "sidebar failed to open" }],
          }
      : null;
    pages.sidebar = { opened: sidebarOpened, overflow: sidebarOverflow, tapTargets: sidebarTap };
    const sidebarShot = await saveShot(page, shotDir, `sidebar-${label}`);
    if (sidebarShot) screenshots.sidebar = sidebarShot;
  } finally {
    await context.close();
  }

  return { viewport, pages, screenshots };
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    printUsage();
    return;
  }

  const playwright = await loadPlaywright();
  const preview = opts.preview ? await startVitePreview(opts.port) : null;
  const baseUrl = (preview ? preview.url : opts.url).replace(/\/+$/, "");

  const executablePath = resolveExecutablePath(opts.executablePath);
  const browser = await playwright.chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
  });

  try {
    const desktop = await auditViewport(browser, baseUrl, DESKTOP_VIEWPORT, opts.shotDir);
    const phone = await auditViewport(browser, baseUrl, PHONE_VIEWPORT, opts.shotDir);

    const overflowFailures = [];
    const tapTargetFailures = [];

    for (const [vpName, result] of [
      ["desktop", desktop],
      ["phone", phone],
    ]) {
      for (const [pageName, metrics] of Object.entries(result.pages)) {
        if (metrics.overflow && !metrics.overflow.ok) {
          overflowFailures.push({ viewport: vpName, page: pageName, ...metrics.overflow });
        }
        if (metrics.tapTargets && !metrics.tapTargets.ok) {
          tapTargetFailures.push({
            viewport: vpName,
            page: pageName,
            violations: metrics.tapTargets.violations,
          });
        }
      }
    }

    const report = {
      baseUrl,
      timestamp: new Date().toISOString(),
      minPhoneTapHeightPx: MIN_PHONE_TAP_HEIGHT,
      passed: overflowFailures.length === 0 && tapTargetFailures.length === 0,
      summary: {
        overflowFailures: overflowFailures.length,
        tapTargetFailureGroups: tapTargetFailures.length,
      },
      desktop,
      phone,
    };

    const json = `${JSON.stringify(report, null, 2)}\n`;
    if (opts.reportPath) {
      await mkdir(dirname(resolve(opts.reportPath)), { recursive: true });
      await writeFile(resolve(opts.reportPath), json, "utf8");
    }
    process.stdout.write(json);

    if (opts.strict && !report.passed) {
      process.exitCode = 1;
    }
  } finally {
    await browser.close();
    if (preview) {
      await preview.stop();
    }
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : String(err));
  process.exitCode = 1;
});
