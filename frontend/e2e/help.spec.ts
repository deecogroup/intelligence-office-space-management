/**
 * E2E tests for DC-85: the visual manual and the "How to fix" panel.
 * Prerequisites: backend at localhost:8000, frontend at localhost:3000.
 * Run: npx playwright test e2e/help.spec.ts
 */

import { expect, test } from "@playwright/test";

const BASE = "http://localhost:3000";
const TENANT_ID = "b7ac05db-664e-5fad-af7b-6e3812e93557"; // BeBee sample data

test.beforeEach(async ({ page }) => {
  await page.goto(BASE);
  await page.evaluate((id) => localStorage.setItem("deeco.devTenant", id), TENANT_ID);
});

test("help page lists the task flows and opens a fix guide", async ({ page }) => {
  await page.goto(`${BASE}/help`);
  await expect(page.getByRole("heading", { name: "How to use the app" })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("region", { name: "Approve a new space" })).toBeVisible();

  await page.getByRole("button", { name: /How to fix: No free space/ }).click();
  const panel = page.getByRole("dialog");
  await expect(panel.getByText("Pick a later date")).toBeVisible();

  // Switch to Vietnamese inside the panel.
  await panel.getByText("VI", { exact: true }).click();
  await expect(panel.getByText("Chọn ngày muộn hơn")).toBeVisible();
  await page.screenshot({ path: "test-results/help-panel.png" });
});

test("the nav has a Help tab", async ({ page }) => {
  await page.goto(`${BASE}/requests`);
  await page.getByRole("link", { name: "Help" }).click();
  await expect(page).toHaveURL(/\/help$/);
});

test("a typed question that matches a guide shows it without the AI", async ({ page }) => {
  let called = false;
  await page.route("**/requests/help-question", (route) => {
    called = true;
    return route.fulfill({ json: { guide_id: null, ai_available: true } });
  });
  await page.goto(`${BASE}/help`);
  await page.getByRole("button", { name: /How to fix: No free space/ }).click();
  const panel = page.getByRole("dialog");
  await panel.getByLabel("Type your question").fill("Where do I add a card?");
  await panel.getByRole("button", { name: "Ask" }).click();
  await expect(panel.getByRole("heading", { name: "No parking card" })).toBeVisible();
  expect(called).toBe(false);
});

test("a common question button shows its guide without the AI", async ({ page }) => {
  let called = false;
  await page.route("**/requests/help-question", (route) => {
    called = true;
    return route.abort();
  });
  await page.goto(`${BASE}/help`);
  await page.getByRole("button", { name: /How to fix: No free space/ }).click();
  const panel = page.getByRole("dialog");
  await panel.getByRole("button", { name: "Where do I add parking cards?" }).click();
  await expect(panel.getByRole("heading", { name: "No parking card" })).toBeVisible();
  expect(called).toBe(false);
});

test("an unclear question goes to the AI, which picks the guide", async ({ page }) => {
  // The answer is stubbed: the model is not called in this test.
  let sent: { guides: { id: string }[]; question: string } | null = null;
  await page.route("**/requests/help-question", async (route) => {
    sent = route.request().postDataJSON();
    await route.fulfill({ json: { guide_id: "sender:block", ai_available: true } });
  });
  await page.goto(`${BASE}/help`);
  await page.getByRole("button", { name: /How to fix: No free space/ }).click();
  const panel = page.getByRole("dialog");
  await panel.getByLabel("Type your question").fill("Someone new emailed us, can they book?");
  await panel.getByRole("button", { name: "Ask" }).click();

  await expect(panel.getByRole("heading", { name: "Sender cannot request" })).toBeVisible();
  expect(sent!.question).toBe("Someone new emailed us, can they book?");
  expect(sent!.guides.some((g) => g.id === "card:block")).toBe(true);
});

test("no guide picked, and the daily limit, show fixed lines", async ({ page }) => {
  let limited = false;
  await page.route("**/requests/help-question", (route) =>
    route.fulfill({
      json: { guide_id: null, ai_available: true, limited },
    }),
  );
  await page.goto(`${BASE}/help`);
  await page.getByRole("button", { name: /How to fix: No free space/ }).click();
  const panel = page.getByRole("dialog");
  await panel.getByLabel("Type your question").fill("What is the weather?");
  await panel.getByRole("button", { name: "Ask" }).click();
  await expect(panel.getByText("No guide for this yet. Ask a colleague.")).toBeVisible();

  limited = true;
  await panel.getByRole("button", { name: "Ask" }).click();
  await expect(panel.getByText(/used today's questions/)).toBeVisible();
});
