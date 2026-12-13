/**
 * QA for DC-98: zone pickers instead of space pickers, Places refused below what is in use,
 * the read-only Spaces page's empty search, and the Parking spaces import tab. Reads only:
 * nothing is saved (the import is checked, never loaded).
 * Prerequisites: backend at localhost:8000 (migration 0044, BeBee sample data seeded with
 * `python -m deeco.modules.parking.seed`), frontend at localhost:3000.
 * Run: npx playwright test e2e/dc98-zone-pickers.spec.ts
 */

import path from "node:path";

import { expect, test } from "@playwright/test";

const BASE = "http://localhost:3000";
const TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557"; // BeBee sample data
const SAMPLE = path.resolve(__dirname, "../../docs/samples/import/parking-spaces.xlsx");

test.beforeEach(async ({ page }) => {
  await page.goto(BASE);
  await page.evaluate((id) => localStorage.setItem("deeco.devTenant", id), TENANT_ID);
});

function openOptions(page: import("@playwright/test").Page) {
  return page.locator(".ant-select-dropdown:visible .ant-select-item-option");
}

test("the registration form offers zones, with a full zone disabled", async ({ page }) => {
  await page.goto(`${BASE}/admin/registration`);
  await page.getByRole("button", { name: "Add registration" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Company", { exact: true }).click();
  await openOptions(page).filter({ hasText: "Acme" }).first().click();
  await dialog.getByLabel("Owner", { exact: true }).click();
  await openOptions(page).filter({ hasText: "Nguyễn Văn Anh" }).click();
  await dialog.getByLabel("Vehicle", { exact: true }).click();
  await openOptions(page).filter({ hasText: "+ A vehicle not in Directory yet" }).click();
  await dialog.getByLabel("Vehicle type", { exact: true }).click();
  await openOptions(page).filter({ hasText: /^Scooter$/ }).click();

  await dialog.getByLabel("Zone", { exact: true }).click();
  // S1 is full in the sample data: listed, but it cannot be picked.
  await expect(openOptions(page).filter({ hasText: "Any zone (the first free space)" })).toBeVisible();
  await expect(
    page.locator(".ant-select-dropdown:visible .ant-select-item-option-disabled"),
  ).toHaveText(["S1 · no free space"]);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Cancel" }).click();
});

test("fewer places than in use is refused on the Places field", async ({ page }) => {
  await page.goto(`${BASE}/admin/zones`);
  await page.getByRole("row", { name: /^C1\b/ }).getByRole("button", { name: /Actions/ }).click();
  await page.getByRole("menuitem", { name: "Edit zone" }).click();
  const drawer = page.getByRole("dialog");
  // C1 has spaces, so its vehicle type stays.
  await expect(drawer.getByLabel("Vehicle type")).toBeDisabled();
  await drawer.getByLabel("Places").fill("1");
  await drawer.getByRole("button", { name: "Save zone" }).click();
  const places = drawer.locator(".ant-form-item").filter({ has: page.getByLabel("Places") });
  await expect(places.locator(".ant-form-item-explain-error")).toBeVisible();
  await drawer.getByRole("button", { name: "Cancel" }).click();
});

test("a search with no match shows the empty state", async ({ page }) => {
  await page.goto(`${BASE}/admin/spaces`);
  await page.getByLabel("Search by space, old number or holder").fill("zzzz-none");
  await expect(page.getByText("No space matches.")).toBeVisible();
});

test("the Parking spaces import reads Places and refuses too few", async ({ page }) => {
  await page.goto(`${BASE}/admin/import/spaces`);
  await page.locator('input[type="file"]').setInputFiles(SAMPLE);
  await page.getByRole("button", { name: "Check file" }).click();
  await expect(page.getByRole("button", { name: /^Load / })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("columnheader", { name: "Places" }).first()).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Space number" })).toHaveCount(0);
  await expect(page.getByText(/Places 2 is too few/)).toBeVisible();
  await expect(page.getByText(/Places 5 differs from row 4/)).toBeVisible();
  await expect(page.getByText(/Zone 'S 2' cannot start space numbers/)).toBeVisible();
});
