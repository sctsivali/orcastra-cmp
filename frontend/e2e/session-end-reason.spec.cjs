const { test, expect } = require("@playwright/test");
const { authenticate, installApiFixtures } = require("./support/fixtures.cjs");

// A disconnect row says why its session ended, so a revoked console link reads as revoked and not
// as the customer closing the tab. Rows from before the reason was kept show nothing extra.

function row(id, endReason) {
  return {
    id,
    session_id: `e2e-${id}`,
    event_type: "disconnect",
    instance_name: `e2e-vm-${id}`,
    host: "e2e-node",
    project: "default",
    protocol: "websocket-terminal",
    user_id: "e2e",
    user_email: "partner@example.test",
    user_role: "partner",
    duration_seconds: 60,
    download_bytes: 10,
    upload_bytes: 10,
    is_break_glass: false,
    end_reason: endReason,
    created_at: `2026-12-15T10:0${id}:00Z`,
  };
}

test("the session history says why each session ended", async ({ page, context }) => {
  await authenticate(context, "partner");
  await installApiFixtures(page, "partner");
  await page.route(/\/api\/v1\/console\/sessions\/active/, (route) => route.fulfill({ json: [] }));
  await page.route(/\/api\/v1\/console\/sessions\/audit/, (route) => route.fulfill({
    json: {
      logs: [row(1, "access_revoked:access_ended"), row(2, "terminated"), row(3, null)],
      total: 3,
      has_more: false,
    },
  }));
  await page.goto("/inventory/sessions");
  await page.getByRole("tab", { name: /History/ }).click();

  const revoked = page.getByRole("row", { name: /e2e-vm-1/ });
  await expect(revoked).toContainText("Access revoked", { timeout: 15_000 });
  await expect(page.getByRole("row", { name: /e2e-vm-2/ })).toContainText("Terminated by an operator");
  const legacy = page.getByRole("row", { name: /e2e-vm-3/ });
  await expect(legacy).not.toContainText("Closed by the viewer");

  await revoked.getByRole("button", { name: /Show details for the disconnect on e2e-vm-1/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Ended Because")).toBeVisible();
  await expect(dialog).toContainText("Access revoked");
});
