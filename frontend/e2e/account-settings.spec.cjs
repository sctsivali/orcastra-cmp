const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow } = require("./support/fixtures.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");

// Settings > Account for every role: this session marked, the sign-in before it named, the
// account's own log lines, and the account menu's line. Reads are fixtures; the live stack's
// recording is proven by the harness (qa-orcastra tests/account-activity.spec.ts).

const CURRENT = "11111111-1111-5111-8111-111111111111";
const PREVIOUS = "22222222-2222-5222-8222-222222222222";
const DAY_MS = 24 * 60 * 60 * 1000;

function signIns(now) {
  return {
    items: [
      {
        id: CURRENT,
        signed_in_at: new Date(now - 60 * 1000).toISOString(),
        method: "identity_provider",
        client_ip: null,
        user_agent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.85 Safari/537.36",
      },
      {
        id: PREVIOUS,
        signed_in_at: new Date(now - 2 * DAY_MS).toISOString(),
        method: "identity_provider",
        client_ip: "203.0.113.7",
        user_agent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
      },
    ],
    retention_days: 365,
  };
}

function logLine(id, fields) {
  return {
    id, kind: "audit", severity: "info", cluster_id: null, project: null, resource_type: null,
    resource_name: null, action: "auth.login", message: "Signing in", actor_email: null, actor_role: null,
    actor_kind: "user", api_key_id: null, result: "success", request_id: null, event_id: null, task_id: null,
    target_organization_id: null, details: null, ...fields,
  };
}

function activity(now) {
  return {
    entries: [
      logLine(2, { ts: new Date(now - 5 * 60 * 1000).toISOString(), action: "instance.start", message: "Starting instance web-1",
        cluster_id: "lab-1", project: "default", resource_type: "instance", resource_name: "web-1" }),
      logLine(1, { ts: new Date(now - 60 * 1000).toISOString() }),
      logLine(3, { ts: new Date(now - 10 * 60 * 1000).toISOString(), action: "instance.delete", message: "Deleting instance db-1: denied",
        cluster_id: "lab-1", project: "default", result: "denied" }),
    ],
    total: 3, limit: 100, offset: 0, has_more: false,
  };
}

for (const role of ["admin", "partner", "tenant"]) {
  test(`${role} reads its own sign-ins and activity on the Account tab`, async ({ page }, testInfo) => {
    const now = Date.now();
    await authenticate(page.context(), role, { tokenFields: { signInId: CURRENT } });
    const api = await installSettingsFixtures(page, role, { reads: { "/me/sign-ins": signIns(now), "/cluster-log": activity(now) } });
    await page.goto("/settings/account");
    await expect(page.getByRole("tab", { name: "Account", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText(`${role}@e2e.invalid`, { exact: true })).toBeVisible();

    const previous = page.locator("dl div", { hasText: "Previous Sign-In" });
    await expect(previous).toContainText("Firefox 133 on Windows, 203.0.113.7");
    await expect(page.locator("dl div", { hasText: "This Session" })).toContainText("Chrome 131 on Linux");
    await expect(page.locator('tr[data-current="true"]')).toHaveCount(1);
    await expect(page.locator('tr[data-current="true"]')).toContainText("This session");
    await expect(page.getByText("An address is recorded only when the dashboard runs behind a proxy it trusts")).toBeVisible();

    // My Activity: the account's own lines, newest first, a refusal said plainly.
    const rows = page.locator("tr[data-action]");
    await expect(rows).toHaveCount(3);
    await expect(rows.first()).toContainText("Signing in");
    await expect(page.locator('tr[data-action="instance.delete"]')).toContainText("Refused");
    const read = api.requests.find((entry) => entry.path === "/cluster-log");
    expect(new URLSearchParams(read.search).get("actor"), "the server is asked for this account's lines only").toBe("me");

    // The history filters like any house table.
    await page.getByPlaceholder("Search sign-ins by browser or address").fill("Firefox");
    await expect(page.locator("tr", { hasText: "203.0.113.7" })).toHaveCount(1);
    await expect(page.locator('tr[data-current="true"]')).toHaveCount(0);
    await page.getByPlaceholder("Search sign-ins by browser or address").fill("");

    await page.setViewportSize({ width: 375, height: 800 });
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, `${role}-account-tab-375`);
    await expectCleanSettingsHarness(api);
  });
}

test("the account menu names the previous sign-in and opens the Account tab", async ({ page }) => {
  const now = Date.now();
  await authenticate(page.context(), "tenant", { tokenFields: { signInId: CURRENT } });
  const api = await installSettingsFixtures(page, "tenant", { reads: { "/me/sign-ins": signIns(now) } });
  await page.goto("/settings");
  await page.getByRole("button", { name: "Account menu" }).click();
  const item = page.getByRole("menuitem", { name: /Account activity/ });
  await expect(item).toContainText("Previous sign-in 2d ago");
  await item.click();
  await expect(page).toHaveURL(/\/settings\/account$/);
  await expectCleanSettingsHarness(api);
});

test("a first sign-in and a server without the activity log read plainly", async ({ page }) => {
  await authenticate(page.context(), "partner", { tokenFields: { signInId: CURRENT } });
  const api = await installSettingsFixtures(page, "partner");
  // Registered after the fixture, so it answers first: the task journal is off on this server.
  await page.route("**/api/v1/cluster-log**", (route) => route.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.goto("/settings/account");
  await expect(page.getByText("No sign-in recorded yet", { exact: true })).toBeVisible();
  await expect(page.getByText("The activity log is turned off on this server", { exact: true })).toBeVisible();
  // A setting's name is for whoever runs the server, never for the reader of this page.
  await expect(page.getByText(/TASK_JOURNAL/)).toHaveCount(0);
  await expectCleanSettingsHarness(api);
});

test("a failed sign-in read offers a retry instead of an empty history", async ({ page }) => {
  await authenticate(page.context(), "admin", { tokenFields: { signInId: CURRENT } });
  const api = await installSettingsFixtures(page, "admin");
  // The query client retries a failed read once, so two failures reach the page.
  let failures = 2;
  await page.route("**/api/v1/me/sign-ins**", async (route) => {
    if (failures-- > 0) return route.fulfill({ status: 503, json: { detail: "Fixture backend busy" } });
    return route.fulfill({ json: signIns(Date.now()) });
  });
  await page.goto("/settings/account");
  await expect(page.getByText("Could not load sign-ins", { exact: true })).toBeVisible();
  await expect(page.getByText("No sign-in recorded yet", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Retry", exact: true }).first().click();
  await expect(page.locator('tr[data-current="true"]')).toHaveCount(1);
  await expectCleanSettingsHarness(api);
});
