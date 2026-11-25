/**
 * E2E tests for DC-51: Change vehicle on an active allocation.
 *
 * Flow:
 *   1. Open Parking → Vehicles page (dev tenant BeBee pre-selected).
 *   2. Find a row with an active allocation and open the Actions dropdown.
 *   3. Click "Change vehicle" — ChangeVehicleModal opens.
 *   4. Modal shows current vehicle info and loads a preview from the backend.
 *   5. If the owner has a second vehicle, pick it and approve.
 *      If not, add a new vehicle via "Add a new vehicle for this owner" first.
 *
 * Prerequisites: backend running at localhost:8000, seed data loaded.
 * Run: npx playwright test e2e/change-vehicle.spec.ts --headed
 */

import { expect, test } from "@playwright/test";

const BASE = "http://localhost:3000";
const TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557"; // BeBee sample data

/** Open the Change vehicle modal on the first active allocation in the table. */
async function openChangeVehicleModal(page: import("@playwright/test").Page) {
  await page.goto(`${BASE}/parking/vehicles`);
  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();
  await page.getByText("Change vehicle", { exact: true }).click();
  await expect(page.locator(".ant-modal-title")).toContainText("Change vehicle · space", {
    timeout: 5_000,
  });
  // Wait for backend preview to load.
  await expect(page.locator(".ant-modal .ant-spin-spinning")).toBeHidden({ timeout: 10_000 });
}

test.beforeEach(async ({ page }) => {
  // Set the dev tenant in localStorage so the app uses BeBee data.
  await page.goto(BASE);
  await page.evaluate(
    (id) => localStorage.setItem("deeco.devTenant", id),
    TENANT_ID,
  );
});

test("parking vehicles page loads with allocations", async ({ page }) => {
  await page.goto(`${BASE}/parking/vehicles`);

  // Table header should appear.
  await expect(page.getByRole("columnheader", { name: "Plate" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("columnheader", { name: "Card code" })).toBeVisible();

  // At least one Actions button should appear (seed data has allocations).
  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await expect(firstActions).toBeVisible({ timeout: 10_000 });
});

test("Change vehicle modal opens from Actions dropdown", async ({ page }) => {
  await page.goto(`${BASE}/parking/vehicles`);

  // Wait for the first enabled Actions button.
  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();

  // Click "Change vehicle" in the dropdown.
  await page.getByText("Change vehicle", { exact: true }).click();

  // Modal title should contain "Change vehicle · space".
  await expect(page.locator(".ant-modal-title")).toContainText("Change vehicle · space", {
    timeout: 5_000,
  });

  // Form should show "Current vehicle" and "New vehicle" selector.
  await expect(page.getByText("Current vehicle")).toBeVisible();
  await expect(
    page.getByRole("combobox", { name: "New vehicle" }),
  ).toBeVisible();

  // Rules section should be present.
  await expect(page.getByText("Rules")).toBeVisible();
});

test("modal loads preview from backend (spinner resolves)", async ({
  page,
}) => {
  await page.goto(`${BASE}/parking/vehicles`);

  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();
  await page.getByText("Change vehicle", { exact: true }).click();

  // Wait for the spinner to disappear — means backend preview returned.
  await expect(page.locator(".ant-modal .ant-spin-spinning")).toBeHidden({ timeout: 10_000 });

  // "Approve vehicle change" button should now exist.
  await expect(
    page.getByRole("button", { name: "Approve vehicle change" }),
  ).toBeVisible();
});

test("Approve vehicle change button is disabled when no new vehicle selected", async ({
  page,
}) => {
  await page.goto(`${BASE}/parking/vehicles`);

  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();
  await page.getByText("Change vehicle", { exact: true }).click();

  // Wait for preview to load.
  await expect(page.locator(".ant-modal .ant-spin-spinning")).toBeHidden({ timeout: 10_000 });

  // Without selecting a new vehicle the approve button must be disabled.
  const approveBtn = page.getByRole("button", {
    name: "Approve vehicle change",
  });
  await expect(approveBtn).toBeDisabled();
});

test("closing modal with Cancel works", async ({ page }) => {
  await page.goto(`${BASE}/parking/vehicles`);

  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();
  await page.getByText("Change vehicle", { exact: true }).click();

  await expect(page.locator(".ant-modal-title")).toContainText("Change vehicle · space");

  // Cancel should close the modal.
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator(".ant-modal-title")).toBeHidden({
    timeout: 3_000,
  });
});

test("Add new vehicle form appears when link is clicked", async ({ page }) => {
  await page.goto(`${BASE}/parking/vehicles`);

  const firstActions = page.getByRole("button", { name: /Actions/ }).first();
  await firstActions.waitFor({ timeout: 10_000 });
  await firstActions.click();
  await page.getByText("Change vehicle", { exact: true }).click();

  await expect(page.locator(".ant-modal-title")).toContainText("Change vehicle · space");

  // Click the add-vehicle link.
  await page.getByText("Add a new vehicle for this owner").click();

  // Plate and Make and model inputs should appear.
  await expect(page.getByRole("textbox", { name: "Plate" })).toBeVisible();
  await expect(
    page.getByRole("textbox", { name: "Make and model" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Add vehicle" }),
  ).toBeVisible();
});

test("full approve flow: add new vehicle → select → approve → see success and history", async ({
  page,
}) => {
  // Use a standard Vietnamese scooter plate so the backend accepts it without confirmation.
  // Format: 59-Z{digit} {3digits}.{2digits} — unique per test run via the current timestamp.
  const ts = Date.now().toString();
  const plate = `59-Z${ts.slice(-1)} ${ts.slice(-4, -1)}.${ts.slice(-6, -4)}`;

  // Find the first allocation that is not blocked for a vehicle change today.
  // Row 0 is skipped (future start date). Any row already changed today will show
  // an error alert (.ant-alert-error) in the preview — skip those too and try the next.
  await page.goto(`${BASE}/parking/vehicles`);
  const allActions = page.getByRole("button", { name: /Actions/ });
  await allActions.first().waitFor({ timeout: 10_000 });

  const dialog = page.getByRole("dialog");
  let found = false;
  const total = await allActions.count();

  for (let i = 1; i < total; i++) {
    await allActions.nth(i).click();
    // Click in the currently-open dropdown only (not in stale menus left in the DOM).
    await page
      .locator(".ant-dropdown:not(.ant-dropdown-hidden)")
      .getByText("Change vehicle", { exact: true })
      .click();
    await expect(page.locator(".ant-modal-title")).toContainText("Change vehicle · space", {
      timeout: 5_000,
    });
    await expect(page.locator(".ant-modal .ant-spin-spinning")).toBeHidden({ timeout: 10_000 });

    // Skip allocations where the effective date is blocked (future start or already changed today).
    // "Ngày hiệu lực" in the error = date-related block that adding a vehicle can't fix.
    // "Biển số mới chưa có" = normal "no vehicle selected yet" state → do NOT skip.
    const dateBlockAlert = dialog
      .locator(".ant-alert-error")
      .filter({ hasText: /Ngày hiệu lực/ });
    if (await dateBlockAlert.isVisible({ timeout: 500 }).catch(() => false)) {
      await page.getByRole("button", { name: "Cancel" }).click();
      await expect(page.locator(".ant-modal-title")).toBeHidden({ timeout: 3_000 });
      continue;
    }
    found = true;
    break;
  }
  expect(found, "No allocation available for vehicle change (all blocked or future-dated)").toBe(
    true,
  );

  // Step 1: add a new vehicle for the owner.
  await dialog.getByText("Add a new vehicle for this owner").click();
  await dialog.getByRole("textbox", { name: "Plate" }).fill(plate);
  await dialog.getByRole("textbox", { name: "Make and model" }).fill("Honda Wave");
  await dialog.getByRole("button", { name: "Add vehicle" }).click();

  // The backend may ask for plate confirmation if the format is non-standard.
  const confirmBtn = page.getByRole("button", { name: "Save as unverified" });
  if (await confirmBtn.isVisible({ timeout: 8_000 }).catch(() => false)) {
    await confirmBtn.click();
  }

  // Step 2: wait for the add-vehicle form to close (Plate input disappears).
  await expect(dialog.getByRole("textbox", { name: "Plate" })).toBeHidden({ timeout: 10_000 });

  // The vehicle list reloads and the new vehicle is auto-selected in the dropdown.
  // Check that the dialog's label area shows the selected plate text.
  await expect(dialog).toContainText(plate, { timeout: 10_000 });

  // Step 3: effective date defaults to today — no change needed.

  // Step 4: approve button must be enabled once a valid new vehicle is selected.
  const approveBtn = page.getByRole("button", { name: "Approve vehicle change" });
  await expect(approveBtn).toBeEnabled({ timeout: 8_000 });
  await approveBtn.click();

  // Step 5: success screen — allocation shows new vehicle.
  await expect(page.locator(".ant-alert-success, .ant-alert-info")).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByText(plate).first()).toBeVisible();

  // Step 6: vehicle history table should show the new vehicle's plate as a row.
  await expect(page.getByText("Vehicle history")).toBeVisible();
  await expect(dialog.getByRole("cell", { name: plate, exact: true })).toBeVisible();

  // Step 7: bilingual confirmation draft (EN / VI tabs) should be present.
  await expect(page.getByText("Confirmation draft")).toBeVisible();

  // Step 9: Done button closes the modal.
  await page.getByRole("button", { name: "Done" }).click();
  await expect(page.locator(".ant-modal-title")).toBeHidden({ timeout: 3_000 });
});
