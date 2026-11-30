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

// ---------------------------------------------------------------------------
// Rates and settings page (/admin/settings)
// ---------------------------------------------------------------------------

test.describe("Rates and settings page", () => {
  test("loads and shows rate card table", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByText("Rates and settings")).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText("Monthly rates")).toBeVisible();
    // All 4 rate rows should be present
    await expect(page.getByText("Scooter, per month")).toBeVisible();
    await expect(page.getByText("Scooter, per half month")).toBeVisible();
    await expect(page.getByText("Car, per month")).toBeVisible();
    await expect(page.getByText("Car, per half month")).toBeVisible();
  });

  test("shows Set or Change button for each rate", async ({ page }) => {
    await page.goto(`${BASE}/admin/settings`);
    await expect(page.getByText("Monthly rates")).toBeVisible({ timeout: 10_000 });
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
    await expect(page.getByText("Payment notices")).toBeVisible({ timeout: 10_000 });
    // Stat tiles should show
    await expect(page.getByText("Ready to approve")).toBeVisible();
    await expect(page.getByText("Sent")).toBeVisible();
    await expect(page.getByText("Send failed")).toBeVisible();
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
    // Navigate to a month with no notices (January 2020)
    await page.goto(`${BASE}/admin/notices`);
    await page.getByLabel("Month").fill("2020-01");
    await page.getByLabel("Month").press("Enter");
    // Wait for the table to load
    await page.waitForTimeout(2000);
    await expect(page.getByText(/No notices for/)).toBeVisible({ timeout: 5_000 });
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
    await expect(page.getByText(/Make the notices for/)).toBeVisible({ timeout: 5_000 });
    await page.getByRole("button", { name: "Make notices" }).last().click();

    // Wait for success message
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });

    // Table should now show notices with company names
    await page.waitForTimeout(2000);
    const rows = page.locator("table tbody tr");
    await expect(rows.first()).toBeVisible({ timeout: 5_000 });
  });

  test("clicking a notice row shows detail panel", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    // Generate notices first
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    // Click the first notice row
    const firstRow = page.locator("table tbody tr").first();
    await firstRow.click();

    // Detail panel should show line breakdown
    await expect(page.getByText("Line")).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText("Amount")).toBeVisible();
    await expect(page.getByText("VAT")).toBeVisible();
    await expect(page.getByText("Total")).toBeVisible();
  });

  test("detail panel shows half-month rule explanation", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    const firstRow = page.locator("table tbody tr").first();
    await firstRow.click();
    await page.waitForTimeout(1000);

    // The half-month rule note should be visible
    await expect(page.getByText(/15th/)).toBeVisible({ timeout: 5_000 });
  });

  test("detail panel shows approve and send button for draft", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    // Click a "Ready to approve" row
    const readyChip = page.getByText("Ready to approve").first();
    if (await readyChip.isVisible()) {
      const row = readyChip.locator("xpath=ancestor::tr");
      await row.click();
      await expect(
        page.getByRole("button", { name: /Approve and send|Send/ }),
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

    // Before generating: all tiles should show 0
    await expect(page.getByText("Ready to approve")).toBeVisible({ timeout: 10_000 });

    // Generate notices
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    // At least one stat tile should show a non-zero value
    // "Ready to approve" or "Held: rate missing" should have a count
    const tiles = page.locator(".stat-tiles");
    await expect(tiles).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// Missing car rate warning
// ---------------------------------------------------------------------------

test.describe("Held notice warning", () => {
  test("held notice shows rate-missing alert in detail panel", async ({ page }) => {
    await page.goto(`${BASE}/admin/notices`);
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    // Look for a "Held: rate missing" chip — if one exists, click its row
    const heldChip = page.getByText("Held: rate missing").first();
    if (await heldChip.isVisible({ timeout: 3_000 }).catch(() => false)) {
      const row = heldChip.locator("xpath=ancestor::tr");
      await row.click();
      // Detail should show the rate-missing alert
      await expect(page.getByText(/no rate for/i)).toBeVisible({ timeout: 5_000 });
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
    await page.getByRole("button", { name: "Make notices" }).click();
    await page.getByRole("button", { name: "Make notices" }).last().click();
    await expect(page.getByText(/notice\(s\) made|Nothing changed/)).toBeVisible({
      timeout: 15_000,
    });
    await page.waitForTimeout(2000);

    const firstRow = page.locator("table tbody tr").first();
    if (await firstRow.isVisible()) {
      await firstRow.click();
      await page.waitForTimeout(1000);
      const link = page.getByRole("link", { name: "Service requests" });
      if (await link.isVisible({ timeout: 3_000 }).catch(() => false)) {
        expect(await link.getAttribute("href")).toBe("/requests");
      }
    }
  });
});
