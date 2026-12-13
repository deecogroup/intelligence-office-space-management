/**
 * E2E tests for DC-98: parking managed by zone only, space numbers made by code.
 * Prerequisites: backend at localhost:8000 (migration 0044, BeBee sample data seeded),
 * frontend at localhost:3000.
 * Run: npx playwright test e2e/zones.spec.ts
 */

import { expect, test } from "@playwright/test";

const BASE = "http://localhost:3000";
const TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557"; // BeBee sample data

test.beforeEach(async ({ page }) => {
  await page.goto(BASE);
  await page.evaluate((id) => localStorage.setItem("deeco.devTenant", id), TENANT_ID);
});

test("a new zone gets its places, numbered by code, and renaming warns", async ({ page }) => {
  // A fresh name each run: zone names are unique per tenant, and at most 12 characters.
  const name = `E${Date.now().toString(36).slice(-6).toUpperCase()}`;
  await page.goto(`${BASE}/admin/zones`);
  await page.getByRole("button", { name: "Add zone" }).click();
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByText("Managed by capacity")).toHaveCount(0);

  // The prefix rule is checked before anything is sent.
  await drawer.getByLabel("Zone name").fill("b 1");
  await drawer.getByRole("button", { name: "Add zone" }).click();
  await expect(drawer.getByText(/Use letters without accents/)).toBeVisible();

  await drawer.getByLabel("Zone name").fill(name.toLowerCase());
  await expect(drawer.getByLabel("Zone name")).toHaveValue(name);
  await drawer.getByLabel("Vehicle type").click();
  await page.getByTitle("Scooter", { exact: true }).click();
  await drawer.getByLabel("Places").fill("3");
  await drawer.getByRole("button", { name: "Add zone" }).click();
  await expect(page.getByText(`Zone ${name} added with 3 places.`)).toBeVisible();

  const row = page.getByRole("row", { name: new RegExp(`^${name}\\b`) });
  await expect(row.getByRole("cell", { name: "3", exact: true }).first()).toBeVisible();

  // Renaming a zone with spaces warns that they are renumbered.
  await row.getByRole("button", { name: /Actions/ }).click();
  await page.getByRole("menuitem", { name: "Edit zone" }).click();
  await page.getByRole("dialog").getByLabel("Zone name").fill(`${name}X`);
  await expect(page.getByText(`${name}-001 becomes ${name}X-001`)).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();

  // Clean up: a zone with no history is deleted with its spaces.
  await row.getByRole("button", { name: /Actions/ }).click();
  await page.getByRole("menuitem", { name: "Delete zone" }).click();
  await page.getByRole("button", { name: "Delete zone" }).click();
  await expect(page.getByText(`Zone ${name} deleted.`)).toBeVisible();
});

test("fewer places refused with a new name too: the error is on Places", async ({ page }) => {
  // Nothing is saved: the rename and the places are one change, refused as a whole.
  await page.goto(`${BASE}/admin/zones`);
  await page.getByRole("row", { name: /^C1\b/ }).getByRole("button", { name: /Actions/ }).click();
  await page.getByRole("menuitem", { name: "Edit zone" }).click();
  const drawer = page.getByRole("dialog");
  await drawer.getByLabel("Zone name").fill("C1X");
  await drawer.getByLabel("Places").fill("1");
  await drawer.getByRole("button", { name: "Save zone" }).click();
  const item = (label: string) =>
    drawer.locator(".ant-form-item").filter({ has: page.getByLabel(label) });
  await expect(item("Places").locator(".ant-form-item-explain-error")).toBeVisible();
  await expect(item("Zone name").locator(".ant-form-item-explain-error")).toHaveCount(0);
  await drawer.getByRole("button", { name: "Cancel" }).click();
});

test("the Parking spaces page is read only and lists the spaces in use", async ({ page }) => {
  await page.goto(`${BASE}/admin/spaces`);
  await expect(page.getByRole("heading", { name: "Parking spaces" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("button", { name: "Add parking spaces" })).toHaveCount(0);
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Actions/ })).toHaveCount(0);
  await expect(page.getByText(/free and blocked places are not listed below/)).toBeVisible();
  // Numbers are made by code: zone name, dash, three digits.
  const first = page.locator(".ant-table-tbody tr.ant-table-row").first().locator("td").first();
  await expect(first).toHaveText(/^[A-Z0-9-]+-\d{3,}/);
});

test("adding a registration picks a zone, never a space", async ({ page }) => {
  await page.goto(`${BASE}/admin/registration`);
  await page.getByRole("button", { name: "Add registration" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Zone, dates and card")).toBeVisible();
  await expect(dialog.getByLabel("Space", { exact: true })).toHaveCount(0);
  await expect(dialog.getByLabel("Zone")).toBeDisabled();
});
