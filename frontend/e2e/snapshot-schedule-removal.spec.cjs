const { test, expect } = require("@playwright/test");
const {
  authenticate,
  capture,
  expectCleanHarness,
  expectNoHorizontalOverflow,
  installApiFixtures,
} = require("./support/fixtures.cjs");

// A schedule whose project is gone stays in the list, and deleting it is the one action left.

const schedule = (id, over = {}) => ({
  id, host: "demo-cluster", project: "retired-project", instance_name: `vm-${id}`, label: `nightly-${id}`,
  frequency: "daily", hour_utc: 3, minute_utc: 0, weekday: null, summary: "daily at 03:00 UTC", keep_last: 3,
  expiry_days: 7, state: "paused", paused_reason: "The project is gone.", next_run_at: null, last_run_at: null,
  last_snapshot_name: null, last_error: null, consecutive_failures: 0, missed_runs: 0,
  created_by: "partner@example.com", created_at: "2026-12-01T03:00:00Z", updated_at: "2026-12-01T03:00:00Z",
  removal_only: false, ...over,
});

for (const role of ["admin", "partner"]) {
  test(`${role} deletes a schedule whose project is gone and can do nothing else with it`, async ({ page }, testInfo) => {
    await authenticate(page.context(), role);
    const api = await installApiFixtures(page, role, { snapshotPage: true });
    const items = [schedule(1, { removal_only: true }), schedule(2, { project: "default" })];
    const removed = [];
    await page.route(/\/api\/v1\/snapshot-schedules(\/\d+)?(\?.*)?$/, (route) => {
      if (route.request().method() !== "DELETE") {
        return route.fulfill({ json: { total: items.length, items } });
      }
      const id = Number(new URL(route.request().url()).pathname.split("/").pop());
      removed.push(id);
      items.splice(items.findIndex((item) => item.id === id), 1);
      return route.fulfill({ json: { success: true, message: "Schedule removed." } });
    });

    await page.goto("/inventory/snapshots");
    await page.getByRole("button", { name: "Actions for schedule nightly-1" }).click();
    for (const name of [/Run Now/, /Resume/]) {
      const item = page.getByRole("menuitem", { name });
      await expect(item).toHaveAttribute("aria-disabled", "true");
      await expect(item).toContainText("Its project or organization is gone, so it can only be deleted");
    }
    await capture(page, testInfo, `${role}-schedule-removal-only`);
    await page.getByRole("menuitem", { name: "Delete Schedule" }).click();
    await page.getByRole("button", { name: "Delete schedule", exact: true }).click();
    await expect(page.getByText("nightly-1", { exact: true })).toHaveCount(0);
    expect(removed).toEqual([1]);

    await page.getByRole("button", { name: "Actions for schedule nightly-2" }).click();
    await expect(page.getByRole("menuitem", { name: "Resume", exact: true })).not.toHaveAttribute("aria-disabled", "true");
    await page.keyboard.press("Escape");
    await expectNoHorizontalOverflow(page);
    await expectCleanHarness(api);
  });
}
