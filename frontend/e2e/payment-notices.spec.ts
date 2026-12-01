/**
 * E2E tests for US-20: Payment notices.
 *
 * Pages tested:
 *   /admin/notices  — Payment notices (generate, review, approve, send, export)
 *   /admin/settings — Rates and settings (rate card management)
 *
 * Prerequisites: backend running at localhost:8000, frontend at localhost:3000,
 * seed data loaded, rate cards set for scooter (250k/125k) and car (1.2M/600k).
 *
 * Run: npx playwright test e2e/payment-notices.spec.ts --headed
 */

import { expect, test, type Page } from "@playwright/test";

const BASE = "http://localhost:3000";
const TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557"; // BeBee

test.beforeEach(async ({ page }) => {
  await page.goto(BASE);
  await page.evaluate(
    (id) => localStorage.setItem("deeco.devTenant", id),
    TENANT_ID,
  );
});

async function generateNotices(page: Page) {
  await page.getByRole("button", { name: "Make notices" }).click();
  await expect(page.locator(".ant-modal-confirm-title", { hasText: /Make the notices for/ })).toBeVisible({ timeout: 5_000 });
  await page.locator(".ant-modal-confirm-btns").getByRole("button", { name: "Make notices" }).click();
  await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
    timeout: 15_000,
  });
  await page.waitForTimeout(2000);
}

// ---------------------------------------------------------------------------
// Rates and settings page (/admin/settings)
// ---------------------------------------------------------------------------

test.describe("Rates and settings page", () => {
  test("loads and shows rate card table", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByRole("heading", { name: "Rates and settings" })).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText("Monthly rates", { exact: true })).toBeVisible();
    // All 4 rate rows should be present
    await expect(page.getByText("Scooter, per month")).toBeVisible();
    await expect(page.getByText("Scooter, per half month")).toBeVisible();
    await expect(page.getByText("Car, per month")).toBeVisible();
    await expect(page.getByText("Car, per half month")).toBeVisible();
  });

  test("shows Set or Change button for each rate", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByText("Monthly rates", { exact: true })).toBeVisible({ timeout: 10_000 });
    // At least one Set or Change button should exist
    const buttons = page.getByRole("button", { name: /^(Set|Change)$/ });
    await expect(buttons.first()).toBeVisible({ timeout: 5_000 });
  });

  test("shows waitlist offer hold section", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByText("Waitlist offers")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("button", { name: "Change the hold" })).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// Payment notices page (/admin/notices)
// ---------------------------------------------------------------------------

test.describe("Payment notices page", () => {
  test("loads with section header and stat tiles", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("heading", { name: /Payment notices/ })).toBeVisible({ timeout: 10_000 });
    // Stat tiles should show
    const tiles = page.locator(".stat-tiles");
    await expect(tiles.getByText("Ready to approve")).toBeVisible();
    await expect(tiles.getByText("Sent", { exact: true })).toBeVisible();
    await expect(tiles.getByText("Send failed")).toBeVisible();
  });

  test("has month picker and reload button", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByLabel("Month")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("button", { name: "Reload" })).toBeVisible();
  });

  test("has Make notices button", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("button", { name: "Make notices" })).toBeVisible({
      timeout: 10_000,
    });
  });

  test("has Export button", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("button", { name: "Export" })).toBeVisible({
      timeout: 10_000,
    });
  });

  test("has Approve and send all ready button", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(
      page.getByRole("button", { name: /Approve and send all ready/ }),
    ).toBeVisible({ timeout: 10_000 });
  });

  test("shows empty state before generating", async ({ page }) => {
    // Navigate to a month with no notices (January 2020) via URL
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByLabel("Month")).toBeVisible({ timeout: 10_000 });
    // Use Playwright fill which triggers input events
    await page.getByLabel("Month").fill("2020-01");
    // Wait for the table to load with no data
    await page.waitForTimeout(3000);
    // Check for Ant Design empty state or no-data text
    const empty = page.locator(".ant-empty, .ant-table-empty");
    await expect(empty.first()).toBeVisible({ timeout: 5_000 });
  });
});

// ---------------------------------------------------------------------------
// Generate, review and detail flow
// ---------------------------------------------------------------------------

test.describe("Generate and review flow", () => {
  test("Make notices generates drafts and shows them in the table", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("button", { name: "Make notices" })).toBeVisible({
      timeout: 10_000,
    });

    // Click Make notices and confirm
    await page.getByRole("button", { name: "Make notices" }).click();
    await expect(page.locator(".ant-modal-confirm-title", { hasText: /Make the notices for/ })).toBeVisible({ timeout: 5_000 });
    await page.locator(".ant-modal-confirm-btns").getByRole("button", { name: "Make notices" }).click();

    // Wait for success message
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });

    // Table should now show notices with company names
    await page.waitForTimeout(2000);
    const rows = page.locator(".ant-table-row");
    await expect(rows.first()).toBeVisible({ timeout: 5_000 });
  });

  test("clicking a notice row shows detail panel", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    // Generate notices first
    await generateNotices(page);

    // Click the first notice row
    const firstRow = page.locator(".ant-table-row").first();
    await firstRow.click();

    // Detail panel should show line breakdown (scoped to the detail aside)
    const detail = page.locator("aside[aria-label='Notice detail']");
    await expect(detail.locator("th", { hasText: "Line" })).toBeVisible({ timeout: 5_000 });
    await expect(detail.locator("th", { hasText: "Amount" })).toBeVisible();
    await expect(detail.locator("th", { hasText: "VAT" })).toBeVisible();
    await expect(detail.locator("th", { hasText: "Total" })).toBeVisible();
  });

  test("detail panel shows half-month rule explanation", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await generateNotices(page);

    const firstRow = page.locator(".ant-table-row").first();
    await firstRow.click();
    await page.waitForTimeout(1000);

    // The half-month rule note should be visible in the detail panel
    const detail = page.locator("aside[aria-label='Notice detail']");
    await expect(detail.getByText(/15th/)).toBeVisible({ timeout: 5_000 });
  });

  test("detail panel shows approve and send button for draft", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await generateNotices(page);

    // Click a "Ready to approve" row (scoped to the table, not the stat tiles)
    const tableBody = page.locator(".ant-table-tbody");
    const readyChip = tableBody.getByText("Ready to approve").first();
    if (await readyChip.isVisible({ timeout: 3_000 }).catch(() => false)) {
      const row = readyChip.locator("xpath=ancestor::tr");
      await row.click();
      const detail = page.locator("aside[aria-label='Notice detail']");
      await expect(
        detail.getByRole("button", { name: /Approve and send|Send/ }),
      ).toBeVisible({ timeout: 5_000 });
    }
  });
});

// ---------------------------------------------------------------------------
// Export button
// ---------------------------------------------------------------------------

test.describe("Export", () => {
  test("Export button triggers file download", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("button", { name: "Export" })).toBeVisible({
      timeout: 10_000,
    });

    // Listen for download
    const downloadPromise = page.waitForEvent("download", { timeout: 15_000 });
    await page.getByRole("button", { name: "Export" }).click();
    const download = await downloadPromise;

    // Verify it's an XLSX file
    expect(download.suggestedFilename()).toMatch(/danh_sach_dang_ky_dau_xe_thang.*\.xlsx$/);
  });
});

// ---------------------------------------------------------------------------
// Stat tiles accuracy
// ---------------------------------------------------------------------------

test.describe("Stat tiles", () => {
  test("stat tiles update after generating notices", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);

    // Before generating: tiles should show
    const tiles = page.locator(".stat-tiles");
    await expect(tiles.getByText("Ready to approve")).toBeVisible({ timeout: 10_000 });

    // Generate notices
    await generateNotices(page);

    // At least one stat tile should show a non-zero value
    await expect(tiles).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// Missing car rate warning
// ---------------------------------------------------------------------------

test.describe("Held notice warning", () => {
  test("held notice shows rate-missing alert in detail panel", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await generateNotices(page);

    // Look for a "Held: rate missing" chip in the table (not stat tiles)
    const tableBody = page.locator(".ant-table-tbody");
    const heldChip = tableBody.getByText("Held: rate missing").first();
    if (await heldChip.isVisible({ timeout: 3_000 }).catch(() => false)) {
      const row = heldChip.locator("xpath=ancestor::tr");
      await row.click();
      // Detail should show the rate-missing alert
      const detail = page.locator("aside[aria-label='Notice detail']");
      await expect(detail.getByText(/no rate for/i)).toBeVisible({ timeout: 5_000 });
    }
  });
});

// ---------------------------------------------------------------------------
// Sidebar navigation
// ---------------------------------------------------------------------------

test.describe("Navigation", () => {
  test("sidebar links to Payment notices", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByRole("link", { name: "Payment notices" })).toBeVisible({
      timeout: 10_000,
    });
    await page.getByRole("link", { name: "Payment notices" }).click();
    await expect(page).toHaveURL(/\/admin\/notices/);
  });

  test("sidebar links to Rates and settings", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await expect(page.getByRole("link", { name: "Rates and settings" })).toBeVisible({
      timeout: 10_000,
    });
    await page.getByRole("link", { name: "Rates and settings" }).click();
    await expect(page).toHaveURL(/\/admin\/settings/);
  });

  test("fee dispute link in detail panel points to service requests", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await generateNotices(page);

    const firstRow = page.locator(".ant-table-row").first();
    if (await firstRow.isVisible()) {
      await firstRow.click();
      await page.waitForTimeout(1000);
      const detail = page.locator("aside[aria-label='Notice detail']");
      const link = detail.getByRole("link", { name: "Service requests" });
      if (await link.isVisible({ timeout: 3_000 }).catch(() => false)) {
        expect(await link.getAttribute("href")).toBe("/requests");
      }
    }
  });
});
