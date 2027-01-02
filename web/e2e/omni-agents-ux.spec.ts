import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test, type Locator, type Page } from "@playwright/test";

const BASE_URL = (process.env.OMNI_E2E_BASE_URL ?? "http://127.0.0.1:5173").replace(/\/+$/, "");
const SHOT_DIR = process.env.OMNI_E2E_SHOT_DIR?.trim() || "";
const LIVE_BLOCKERS = process.env.OMNI_E2E_LIVE_BLOCKERS === "1";

const DESKTOP_VIEWPORT = { width: 1440, height: 900 };
const PHONE_VIEWPORT = { width: 390, height: 844 };
const MIN_PHONE_TAP_HEIGHT = 44;

interface ViewportSpec {
  name: "desktop" | "phone";
  width: number;
  height: number;
}

const VIEWPORTS: ViewportSpec[] = [
  { name: "desktop", ...DESKTOP_VIEWPORT },
  { name: "phone", ...PHONE_VIEWPORT },
];

interface TapTargetAuditItem {
  label: string;
  tag: string;
  role: string | null;
  testId: string | null;
  width: number;
  height: number;
}

async function saveShot(page: Page, name: string): Promise<void> {
  if (!SHOT_DIR) return;
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, `${name}.png`), fullPage: false });
}

async function ensureSidebarOpen(page: Page, isPhone: boolean): Promise<void> {
  const primaryNav = page.locator('[data-testid="sidebar-primary-nav"]');
  if (await primaryNav.isVisible().catch(() => false)) {
    return;
  }
  const openBtn = page.getByRole("button", { name: /Open sidebar/i }).first();
  if (await openBtn.isVisible().catch(() => false)) {
    await openBtn.click();
    await expect(primaryNav).toBeVisible();
  } else if (isPhone) {
    throw new Error("Could not find 'Open sidebar' button on phone viewport");
  }
}

async function clickSidebarTasks(page: Page, isPhone: boolean): Promise<void> {
  await ensureSidebarOpen(page, isPhone);
  const inboxNav = page.locator('[data-testid="inbox-button"]').first();
  if (await inboxNav.isVisible().catch(() => false)) {
    await inboxNav.click();
  } else {
    await page
      .getByRole("link", { name: /^Tasks$/i })
      .first()
      .click();
  }
  await expect(page.getByRole("tablist", { name: "Tasks and Goals" })).toBeVisible();
}

async function clickSidebarAutomations(page: Page, isPhone: boolean): Promise<void> {
  await ensureSidebarOpen(page, isPhone);
  const automationsNav = page.locator('[data-testid="scheduled-tasks-nav"]').first();
  if (await automationsNav.isVisible().catch(() => false)) {
    await automationsNav.click();
  } else {
    await page
      .getByRole("link", { name: /^Automations$/i })
      .first()
      .click();
  }
  await expect(page.getByRole("tab", { name: "Your automations" })).toBeVisible();
}

async function auditContainerTapTargets(
  container: Locator,
  selector: string,
): Promise<TapTargetAuditItem[]> {
  return container.evaluate((root, sel) => {
    const elements = Array.from(root.querySelectorAll(sel));
    const results: TapTargetAuditItem[] = [];
    for (const el of elements) {
      if (!(el instanceof HTMLElement)) continue;
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
        continue;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) continue;
      const ariaLabel = el.getAttribute("aria-label")?.trim();
      const text = el.innerText?.trim().replace(/\s+/g, " ");
      results.push({
        label: ariaLabel || text || el.tagName.toLowerCase(),
        tag: el.tagName.toLowerCase(),
        role: el.getAttribute("role"),
        testId: el.getAttribute("data-testid"),
        width: Math.round(rect.width * 100) / 100,
        height: Math.round(rect.height * 100) / 100,
      });
    }
    return results;
  }, selector);
}

async function assertNoHorizontalOverflow(page: Page, maxWidth: number): Promise<void> {
  const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  expect(
    scrollWidth,
    `Expected documentElement.scrollWidth (${scrollWidth}) <= ${maxWidth}`,
  ).toBeLessThanOrEqual(maxWidth);
}

async function deleteGoalViaApi(page: Page, goalId: string): Promise<void> {
  await page.request
    .delete(`${BASE_URL}/v1/goals/${encodeURIComponent(goalId)}`, {
      headers: { Accept: "application/json" },
    })
    .catch(() => undefined);
}

async function deleteAgentViaApi(page: Page, agentId: string): Promise<void> {
  await page.request
    .delete(`${BASE_URL}/v1/omni-agents/${encodeURIComponent(agentId)}`, {
      headers: { Accept: "application/json" },
    })
    .catch(() => undefined);
}

async function deleteGoalByTitleFallback(page: Page, title: string): Promise<void> {
  const res = await page.request
    .get(`${BASE_URL}/v1/goals`, { headers: { Accept: "application/json" } })
    .catch(() => null);
  if (!res || !res.ok()) return;
  const body: unknown = await res.json().catch(() => null);
  const items = Array.isArray(body)
    ? body
    : body !== null && typeof body === "object" && Array.isArray((body as { data?: unknown }).data)
      ? (body as { data: unknown[] }).data
      : [];
  const matchingIds: string[] = [];
  for (const item of items) {
    if (
      item !== null &&
      typeof item === "object" &&
      "id" in item &&
      "title" in item &&
      typeof (item as { id: unknown }).id === "string" &&
      (item as { title: unknown }).title === title
    ) {
      matchingIds.push((item as { id: string }).id);
    }
  }
  await Promise.all(matchingIds.map((id) => deleteGoalViaApi(page, id)));
}

test.describe("Omni Agents Pillar 5 — browser E2E", () => {
  const createdGoalIds: string[] = [];
  const createdGoalTitles: string[] = [];
  const createdAgentIds: string[] = [];

  test.afterEach(async ({ page }) => {
    const goalIds = createdGoalIds.splice(0);
    const goalTitles = createdGoalTitles.splice(0);
    const agentIds = createdAgentIds.splice(0);
    await Promise.all([
      ...goalIds.map((id) => deleteGoalViaApi(page, id)),
      ...goalTitles.map((title) => deleteGoalByTitleFallback(page, title)),
      ...agentIds.map((id) => deleteAgentViaApi(page, id)),
    ]);
  });

  for (const vp of VIEWPORTS) {
    test(`Global Tasks & Goals clicks-only flow (${vp.name} ${vp.width}x${vp.height})`, async ({
      page,
    }) => {
      const isPhone = vp.name === "phone";
      await page.setViewportSize({ width: vp.width, height: vp.height });

      const uniqueGoalTitle = `E2E Goal ${vp.name} ${Date.now()}`;
      createdGoalTitles.push(uniqueGoalTitle);

      page.on("response", async (response) => {
        if (response.request().method() === "POST" && /\/v1\/goals(\?|$)/.test(response.url())) {
          const payload: unknown = await response.json().catch(() => null);
          const record =
            payload !== null && typeof payload === "object" && "data" in payload
              ? (payload as { data: unknown }).data
              : payload;
          if (
            record !== null &&
            typeof record === "object" &&
            "id" in record &&
            typeof (record as { id: unknown }).id === "string"
          ) {
            createdGoalIds.push((record as { id: string }).id);
          }
        }
      });

      await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
      await clickSidebarTasks(page, isPhone);

      const tasksSubtab = page.locator('[data-testid="global-subtab-tasks"]');
      const goalsSubtab = page.locator('[data-testid="global-subtab-goals"]');
      await expect(tasksSubtab).toHaveAttribute("aria-selected", "true");
      await expect(goalsSubtab).toHaveAttribute("aria-selected", "false");
      await saveShot(page, `global-tasks-${vp.name}`);

      // Switch to Goals subtab and create a goal via the add/new goal button.
      await goalsSubtab.click();
      await expect(goalsSubtab).toHaveAttribute("aria-selected", "true");

      const addGoalButton = page.getByRole("button", { name: /\+?\s*(Add|New) goal/i }).first();
      await expect(addGoalButton).toBeVisible();
      await addGoalButton.click();

      const dialog = page.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await dialog.getByLabel(/Title/i).fill(uniqueGoalTitle);
      await dialog
        .getByLabel(/Success criteria/i)
        .fill("Verify clicks-only goal filtering and cleanup.");
      await dialog.locator('button[type="submit"]').click();
      await expect(dialog).toBeHidden();

      // Verify goal row appears and click "View tasks →".
      const goalRow = page.locator("li", { hasText: uniqueGoalTitle }).first();
      await expect(goalRow).toBeVisible();
      await saveShot(page, `global-goals-${vp.name}`);

      await goalRow.getByRole("button", { name: /View tasks/i }).click();

      // Verify Tasks subtab opens filtered to that goal with removable GoalChip.
      await expect(tasksSubtab).toHaveAttribute("aria-selected", "true");
      const clearChipBtn = page.getByRole("button", { name: "Clear goal filter" });
      await expect(clearChipBtn).toBeVisible();
      await expect(page.getByText(uniqueGoalTitle).first()).toBeVisible();
      await saveShot(page, `global-tasks-filtered-${vp.name}`);

      // Clear GoalChip and verify filter resets.
      await clearChipBtn.click();
      await expect(clearChipBtn).toBeHidden();

      // Verify "Goal:" filter dropdown works.
      const goalFilterTrigger = page.locator('[data-testid="global-tasks-goal-filter"]');
      await expect(goalFilterTrigger).toBeVisible();
      await goalFilterTrigger.click();

      const goalOption = page.getByRole("menuitemradio", { name: uniqueGoalTitle });
      await expect(goalOption).toBeVisible();
      await goalOption.click();
      await expect(page.getByRole("button", { name: "Clear goal filter" })).toBeVisible();

      // Reset via "All goals" option in the dropdown.
      await goalFilterTrigger.click();
      await page.locator('[data-testid="global-tasks-goal-all"]').click();
      await expect(page.getByRole("button", { name: "Clear goal filter" })).toBeHidden();
    });

    test(`Systemic blockers banner & one-click bulk unblock (${vp.name} ${vp.width}x${vp.height})`, async ({
      page,
    }) => {
      const isPhone = vp.name === "phone";
      await page.setViewportSize({ width: vp.width, height: vp.height });

      let bulkUnblockCalls = 0;

      if (!LIVE_BLOCKERS) {
        await page.route("**/v1/needs-you", async (route) => {
          if (route.request().method() !== "GET") {
            await route.continue();
            return;
          }
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              items: [],
              open_count: 3,
              systemic_banners: [
                {
                  id: "blocker-budget-e2e",
                  group_key: "budget:workspace-limit",
                  kind: "model_budget",
                  title: "Model spend limit reached",
                  detail: "Raise the workspace limit to resume paused tasks.",
                  affected_task_ids: ["task-1", "task-2", "task-3"],
                  affected_count: 3,
                  action_label: "Unblock & resume all (3)",
                  action_url: null,
                  can_bulk_unblock: true,
                },
              ],
            }),
          });
        });

        await page.route("**/v1/needs-you/bulk-unblock", async (route) => {
          bulkUnblockCalls += 1;
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              resumed_count: 3,
              task_ids: ["task-1", "task-2", "task-3"],
            }),
          });
        });
      }

      await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
      await clickSidebarTasks(page, isPhone);

      const bannerRegion = page.locator('[aria-label="Systemic problems"]');
      await expect(bannerRegion).toBeVisible();
      await expect(bannerRegion.locator("section")).toHaveCount(1);

      // No noisy "Resolved elsewhere" clutter or buried child threads.
      await expect(page.getByText(/Resolved elsewhere/i)).toHaveCount(0);
      await saveShot(page, `systemic-blocker-banner-${vp.name}`);

      const unblockButton = bannerRegion.getByRole("button", { name: /Unblock|Resume/i }).first();
      await expect(unblockButton).toBeVisible();
      await unblockButton.click();

      await expect(bannerRegion.getByRole("status")).toContainText(/Resumed/i);
      if (!LIVE_BLOCKERS) {
        expect(bulkUnblockCalls).toBe(1);
      }
      await saveShot(page, `systemic-blocker-resumed-${vp.name}`);
    });
  }

  test("Phone 390x844 layout has zero horizontal overflow and >=44px tap targets", async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);
    await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });

    // 1. Sidebar drawer audit.
    await ensureSidebarOpen(page, true);
    await assertNoHorizontalOverflow(page, PHONE_VIEWPORT.width);
    await saveShot(page, "phone-sidebar-drawer");

    const sidebar = page.locator('[data-testid="sidebar-primary-nav"]');
    const sidebarTargets = await auditContainerTapTargets(sidebar, "a, button");
    expect(sidebarTargets.length).toBeGreaterThan(0);
    for (const target of sidebarTargets) {
      expect(
        target.height,
        `Sidebar control "${target.label}" (${target.testId ?? target.tag}) height ${target.height}px < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
    }

    // 2. Global Tasks & Goals audit.
    await clickSidebarTasks(page, true);
    await assertNoHorizontalOverflow(page, PHONE_VIEWPORT.width);
    await saveShot(page, "phone-global-tasks-audit");

    const globalTasksSubtabs = await auditContainerTapTargets(
      page.getByRole("tablist", { name: "Tasks and Goals" }),
      '[role="tab"], button',
    );
    expect(globalTasksSubtabs.length).toBe(2);
    for (const tab of globalTasksSubtabs) {
      expect(
        tab.height,
        `Global Tasks subtab "${tab.label}" height ${tab.height}px < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
    }

    const globalTasksControls = [
      page.locator('[data-testid="global-tasks-new"]'),
      page.locator('[data-testid="global-tasks-goal-filter"]'),
    ];
    const controlBoxes = await Promise.all(
      globalTasksControls.map(async (control) => {
        const visible = await control.isVisible().catch(() => false);
        if (!visible) return null;
        return control.boundingBox();
      }),
    );
    for (const box of controlBoxes) {
      if (box) {
        expect(box.height).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      }
    }

    // Switch to Goals subtab on phone and confirm no overflow.
    await page.locator('[data-testid="global-subtab-goals"]').click();
    await assertNoHorizontalOverflow(page, PHONE_VIEWPORT.width);
    await saveShot(page, "phone-global-goals-audit");

    // 3. Automations audit ("New", "Your automations", "Templates").
    await clickSidebarAutomations(page, true);
    await assertNoHorizontalOverflow(page, PHONE_VIEWPORT.width);
    await saveShot(page, "phone-automations-audit");

    const automationsTargets: Locator[] = [
      page.getByRole("button", { name: /^New$/i }).first(),
      page.getByRole("tab", { name: "Your automations" }),
      page.getByRole("tab", { name: "Templates" }),
    ];
    const automationsBoxes = await Promise.all(
      automationsTargets.map(async (locator) => {
        await expect(locator).toBeVisible();
        const [box, text] = await Promise.all([locator.boundingBox(), locator.innerText()]);
        return { box, text };
      }),
    );
    for (const { box, text } of automationsBoxes) {
      expect(box).not.toBeNull();
      if (box) {
        expect(
          box.height,
          `Automations control "${text}" height ${box.height}px < ${MIN_PHONE_TAP_HEIGHT}px`,
        ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      }
    }
  });

  test("Phone 390x844 agent workspace: Goals & Tasks clears header controls and drawer Close is >=44x44", async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);

    page.on("response", async (response) => {
      if (
        response.request().method() === "POST" &&
        /\/v1\/omni-agents(\?|$)/.test(response.url())
      ) {
        const payload: unknown = await response.json().catch(() => null);
        const record =
          payload !== null && typeof payload === "object" && "data" in payload
            ? (payload as { data: unknown }).data
            : payload;
        if (
          record !== null &&
          typeof record === "object" &&
          "id" in record &&
          typeof (record as { id: unknown }).id === "string"
        ) {
          createdAgentIds.push((record as { id: string }).id);
        }
      }
    });

    await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await ensureSidebarOpen(page, true);

    // Navigate into an agent workspace via the sidebar (prefer Omni if present,
    // otherwise create a throwaway agent through "+ New agent").
    const omniAgentLink = page.getByRole("link", { name: /^Omni$/i }).first();
    if (await omniAgentLink.isVisible().catch(() => false)) {
      await omniAgentLink.click();
    } else {
      await page
        .getByRole("link", { name: /New agent/i })
        .first()
        .click();
      await expect(page.getByRole("button", { name: /Create agent/i })).toBeVisible();
      await page.getByLabel(/Name/i).fill(`E2E Phone Agent ${Date.now()}`);
      await page.getByRole("button", { name: /Create agent/i }).click();
    }

    const goalsTrigger = page.locator('[data-testid="agent-tasks-mobile-trigger"]');
    await expect(goalsTrigger).toBeVisible();
    await assertNoHorizontalOverflow(page, PHONE_VIEWPORT.width);
    await saveShot(page, "phone-agent-workspace-header-clearance");

    // Verify rendered bounding boxes: every visible interactive control inside
    // `.chat-header` (host/model pickers, menu toggle) must sit strictly above
    // the Goals & Tasks button so nothing overlaps or intercepts taps.
    const geometry = await page.evaluate(() => {
      const trigger = document.querySelector('[data-testid="agent-tasks-mobile-trigger"]');
      if (!(trigger instanceof HTMLElement)) {
        return { error: "Missing agent-tasks-mobile-trigger" as const };
      }
      const triggerRect = trigger.getBoundingClientRect();
      const header = document.querySelector(".chat-header");
      const headerRect = header instanceof HTMLElement ? header.getBoundingClientRect() : null;
      const overlappingHeaderControls: {
        label: string;
        bottom: number;
        triggerTop: number;
      }[] = [];
      if (header instanceof HTMLElement) {
        for (const el of Array.from(header.querySelectorAll("button, a, [role='button']"))) {
          if (!(el instanceof HTMLElement)) continue;
          const style = window.getComputedStyle(el);
          if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
            continue;
          }
          const rect = el.getBoundingClientRect();
          if (rect.width === 0 || rect.height === 0) continue;
          const overlapsX = rect.left < triggerRect.right && rect.right > triggerRect.left;
          const overlapsY = rect.top < triggerRect.bottom && rect.bottom > triggerRect.top;
          if (overlapsX && overlapsY) {
            overlappingHeaderControls.push({
              label: el.getAttribute("aria-label") || el.innerText.trim() || el.tagName,
              bottom: Math.round(rect.bottom * 100) / 100,
              triggerTop: Math.round(triggerRect.top * 100) / 100,
            });
          }
        }
      }
      const centerX = triggerRect.left + triggerRect.width / 2;
      const centerY = triggerRect.top + triggerRect.height / 2;
      const hitEl = document.elementFromPoint(centerX, centerY);
      const hitInsideTrigger = hitEl !== null && (hitEl === trigger || trigger.contains(hitEl));
      return {
        error: null,
        trigger: {
          top: Math.round(triggerRect.top * 100) / 100,
          width: Math.round(triggerRect.width * 100) / 100,
          height: Math.round(triggerRect.height * 100) / 100,
        },
        headerBottom: headerRect ? Math.round(headerRect.bottom * 100) / 100 : null,
        overlappingHeaderControls,
        hitInsideTrigger,
        hitTag: hitEl ? `${hitEl.tagName.toLowerCase()}.${hitEl.className}` : null,
      };
    });

    expect(geometry.error).toBeNull();
    if (geometry.error === null) {
      expect(geometry.overlappingHeaderControls).toEqual([]);
      if (geometry.headerBottom !== null) {
        expect(
          geometry.trigger.top,
          `Goals & Tasks top (${geometry.trigger.top}px) must clear .chat-header bottom (${geometry.headerBottom}px)`,
        ).toBeGreaterThanOrEqual(geometry.headerBottom);
      }
      expect(
        geometry.trigger.height,
        `Goals & Tasks height (${geometry.trigger.height}px) < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      expect(
        geometry.hitInsideTrigger,
        `elementFromPoint at Goals & Tasks center hit ${geometry.hitTag} instead of trigger`,
      ).toBe(true);
    }

    // Real click (not force) must open the Goals & Tasks mobile drawer, not "My machines".
    await goalsTrigger.click();
    const drawerTitle = page.getByText(/— Goals & Tasks/i).first();
    await expect(drawerTitle).toBeVisible();
    await expect(page.getByText("My machines")).toHaveCount(0);
    await saveShot(page, "phone-agent-workspace-drawer-open");

    // Verify rendered Close button bounds are >= 44x44px.
    const closeBtn = page.getByRole("button", { name: "Close" }).first();
    await expect(closeBtn).toBeVisible();
    const closeBox = await closeBtn.boundingBox();
    expect(closeBox).not.toBeNull();
    if (closeBox) {
      expect(
        closeBox.width,
        `MobilePanelDrawer Close width (${closeBox.width}px) < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      expect(
        closeBox.height,
        `MobilePanelDrawer Close height (${closeBox.height}px) < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
    }

    await closeBtn.click();
    await expect(drawerTitle).toBeHidden();
  });

  test("Phone 390x844 sidebar agent menu is >=44x44 and unobstructed after reopening scrolled sidebar", async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORT);

    page.on("response", async (response) => {
      if (
        response.request().method() === "POST" &&
        /\/v1\/omni-agents(\?|$)/.test(response.url())
      ) {
        const payload: unknown = await response.json().catch(() => null);
        const record =
          payload !== null && typeof payload === "object" && "data" in payload
            ? (payload as { data: unknown }).data
            : payload;
        if (
          record !== null &&
          typeof record === "object" &&
          "id" in record &&
          typeof (record as { id: unknown }).id === "string"
        ) {
          createdAgentIds.push((record as { id: string }).id);
        }
      }
    });

    await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await ensureSidebarOpen(page, true);

    // Ensure at least one manageable custom agent exists so its ⋯ button is rendered.
    let actionsTrigger = page.locator('[data-testid^="sidebar-agent-actions-"]').first();
    if (!(await actionsTrigger.isVisible().catch(() => false))) {
      await page.locator('[data-testid="sidebar-new-agent-button"]').click();
      await page.getByLabel(/Name/i).fill(`E2E Menu Agent ${Date.now()}`);
      await page.getByRole("button", { name: /Create agent/i }).click();
      await ensureSidebarOpen(page, true);
      actionsTrigger = page.locator('[data-testid^="sidebar-agent-actions-"]').first();
    }
    await expect(actionsTrigger).toBeVisible();

    // Simulate a user who previously scrolled down into Projects/Sessions, then
    // closed and reopened the mobile sidebar drawer.
    await page.evaluate(() => {
      const agentsSection = document.querySelector('[data-testid="sidebar-agents-section"]');
      const scrollNav = agentsSection?.closest("nav");
      if (scrollNav instanceof HTMLElement) {
        scrollNav.scrollTop = 240;
      }
    });

    // Close the mobile sidebar via its backdrop and reopen it.
    await page.mouse.click(PHONE_VIEWPORT.width - 15, Math.round(PHONE_VIEWPORT.height / 2));
    await expect(page.locator('[data-testid="sidebar-primary-nav"]')).toBeHidden();
    await ensureSidebarOpen(page, true);
    await saveShot(page, "phone-sidebar-reopened-agent-menu");

    // Verify rendered bounding box is >= 44x44px and sits strictly below the
    // fixed primary nav ("Workflows" / "Usage") with unobstructed elementFromPoint.
    const menuGeometry = await page.evaluate(() => {
      const btn = document.querySelector('[data-testid^="sidebar-agent-actions-"]');
      if (!(btn instanceof HTMLElement)) {
        return { error: "Missing sidebar-agent-actions button" as const };
      }
      const primaryNav = document.querySelector('[data-testid="sidebar-primary-nav"]');
      const primaryNavBottom =
        primaryNav instanceof HTMLElement
          ? Math.round(primaryNav.getBoundingClientRect().bottom * 100) / 100
          : null;
      const rect = btn.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const hitEl = document.elementFromPoint(cx, cy);
      const hitInsideBtn = hitEl !== null && (hitEl === btn || btn.contains(hitEl));
      return {
        error: null,
        primaryNavBottom,
        rect: {
          top: Math.round(rect.top * 100) / 100,
          width: Math.round(rect.width * 100) / 100,
          height: Math.round(rect.height * 100) / 100,
        },
        hitInsideBtn,
        hitText: hitEl instanceof HTMLElement ? hitEl.innerText.trim().slice(0, 40) : null,
      };
    });

    expect(menuGeometry.error).toBeNull();
    if (menuGeometry.error === null) {
      expect(
        menuGeometry.rect.width,
        `Agent ⋯ menu width (${menuGeometry.rect.width}px) < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      expect(
        menuGeometry.rect.height,
        `Agent ⋯ menu height (${menuGeometry.rect.height}px) < ${MIN_PHONE_TAP_HEIGHT}px`,
      ).toBeGreaterThanOrEqual(MIN_PHONE_TAP_HEIGHT);
      if (menuGeometry.primaryNavBottom !== null) {
        expect(
          menuGeometry.rect.top,
          `Agent ⋯ menu top (${menuGeometry.rect.top}px) must sit below primary nav bottom (${menuGeometry.primaryNavBottom}px)`,
        ).toBeGreaterThanOrEqual(menuGeometry.primaryNavBottom);
      }
      expect(
        menuGeometry.hitInsideBtn,
        `elementFromPoint at agent ⋯ center hit "${menuGeometry.hitText}" instead of actions button`,
      ).toBe(true);
    }

    // Real click opens the agent dropdown menu (Rename/Delete) without navigating to /workflows.
    await actionsTrigger.click();
    await expect(page.getByRole("menuitem", { name: /Rename agent/i })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: /Delete agent/i })).toBeVisible();
    expect(page.url()).not.toContain("/workflows");
  });
});
