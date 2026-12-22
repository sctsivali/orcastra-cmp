const { test, expect } = require("@playwright/test");
const { authenticate, installApiFixtures } = require("./support/fixtures.cjs");

// A Tenant sees that somebody was on its instance, when and in which role, without their identity.

const LIVE = {
  session_id: "s-1", instance_name: "web-1", host: "cluster-a", project: "tenant-a", protocol: "websocket-terminal",
  started_at: Math.floor(Date.now() / 1000) - 125, duration_seconds: 125, connection_status: "connected",
  target_org_slug: null, is_break_glass: true, integration: null,
  bandwidth: { download_bytes: 2048, upload_bytes: 1024, download_rate_bps: 100, upload_rate_bps: 50 },
};

for (const [role, user, label, shown] of [
  ["tenant", { id: "", email: "", role: "admin" }, "Your provider", "Your provider"],
  ["partner", { id: "u", email: "staff@example.test", role: "admin" }, null, "staff@example.test"],
]) {
  test(`${role} opens a live session and reads who, how long and how fast`, async ({ page }) => {
    await authenticate(page.context(), role);
    await installApiFixtures(page, role);
    await page.route(/\/api\/v1\/console\/sessions\/active/, (route) => route.fulfill({ json: [{ ...LIVE, user, user_label: label }] }));
    await page.route(/\/api\/v1\/console\/sessions\/audit/, (route) => route.fulfill({ json: { logs: [], total: 0, has_more: false } }));
    await page.goto("/inventory/sessions");
    await page.getByRole("button", { name: "Show details for the session on web-1" }).click();
    const dialog = page.getByRole("dialog");
    const field = (name) => dialog.locator("dl > div").filter({ has: page.locator("dt").getByText(name, { exact: true }) }).locator("dd");
    await expect(field("User")).toHaveText(shown);
    await expect(field("Role")).toHaveText("Admin");
    await expect(field("Break-Glass")).toHaveText("Yes");
    await expect(field("Duration")).toHaveText("2m 05s");
    await expect(field("Download Rate")).toHaveText(/100/);
  });
}

test("an open live session follows its row, and keeps the last reading once it ends", async ({ page }) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  let reads = 0;
  const user = { id: "u", email: "staff@example.test", role: "admin" };
  await page.route(/\/api\/v1\/console\/sessions\/active/, (route) => {
    reads += 1;
    const rows = reads > 3 ? [] : [{ ...LIVE, user, duration_seconds: 125 + 60 * (reads - 1) }];
    return route.fulfill({ json: rows });
  });
  await page.goto("/inventory/sessions");
  await page.getByRole("button", { name: "Show details for the session on web-1" }).click();
  const dialog = page.getByRole("dialog");
  const duration = dialog.locator("dl > div").filter({ has: page.locator("dt").getByText("Duration", { exact: true }) }).locator("dd");
  await expect(duration).toHaveText("4m 05s", { timeout: 40_000 });
  await expect.poll(() => reads, { timeout: 40_000 }).toBeGreaterThan(3);
  await expect(dialog).toBeVisible();
  await expect(duration).toHaveText("4m 05s");
});
