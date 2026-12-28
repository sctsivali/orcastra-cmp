const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow } = require("./support/fixtures.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");

// Settings > User Groups says which removals OrcaHub has not taken yet, and which it refused.

const USERS = [
  { user_email: "alice@example.com", role: "tenant", organizations: [{ id: 3, name: "Acme", slug: "acme", role: "tenant" }] },
];
const removal = (user_email, state, organization_name = "Acme", organization_id = 3) => ({
  user_email, state, organization_name, organization_id, requested_at: "2026-12-26T09:30:00Z",
});

async function open(page, role, reads) {
  await authenticate(page.context(), role);
  const api = await installSettingsFixtures(page, role, { reads });
  await page.goto("/settings/user-groups");
  await expect(page.getByRole("heading", { name: "Assigned Users" })).toBeVisible();
  return api;
}

for (const role of ["admin", "partner"]) {
  test(`${role} sees what waits for OrcaHub and what OrcaHub refused`, async ({ page }, testInfo) => {
    const api = await open(page, role, {
      "/user-groups": USERS,
      "/user-groups/removals": [
        removal("citra@example.com", "waiting"), removal("citra@example.com", "waiting", "Beta", 4),
        removal("dewi.with-a-very-long-address-that-has-to-wrap@subdomain.example.com", "refused"),
      ],
    });
    const waiting = page.getByTestId("removals-waiting");
    await expect(waiting).toContainText("2 removals are waiting for OrcaHub");
    await expect(waiting.getByRole("listitem")).toHaveCount(2);
    await expect(waiting.getByRole("listitem").nth(1)).toContainText("citra@example.com from Beta, removed");
    const refused = page.getByTestId("removals-refused");
    await expect(refused).toContainText("OrcaHub refused 1 removal");
    await expect(refused).toContainText("remove them in OrcaHub");
    await expect(page.getByRole("cell", { name: "alice@example.com", exact: true })).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, `${role}-member-removals`);
    await expectCleanSettingsHarness(api);
  });
}

test("the notice shows when nobody is left in the list, and goes once OrcaHub took it", async ({ page }) => {
  await page.clock.install();
  const entries = [removal("citra@example.com", "waiting")];
  const api = await open(page, "admin", { "/user-groups": [], "/user-groups/removals": entries });
  await expect(page.getByTestId("removals-waiting")).toContainText("1 removal is waiting for OrcaHub");
  await expect(page.getByText("No users assigned yet")).toBeVisible();
  entries.length = 0;
  await page.clock.runFor(16_000);
  await expect(page.getByTestId("removals-waiting")).toHaveCount(0);
  await expectCleanSettingsHarness(api);
});

test("a list that cannot be read is not taken for an empty one", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installSettingsFixtures(page, "admin", { reads: { "/user-groups": USERS } });
  await page.route(/\/api\/v1\/user-groups\/removals$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.goto("/settings/user-groups");
  await expect(page.getByText("Could not read which removals still wait for OrcaHub.")).toBeVisible({ timeout: 20_000 });
});

test("nothing is said when nothing waits", async ({ page }) => {
  const api = await open(page, "admin", { "/user-groups": USERS });
  await expect(page.getByRole("cell", { name: "alice@example.com", exact: true })).toBeVisible();
  await expect(page.getByTestId("removals-waiting")).toHaveCount(0);
  await expect(page.getByTestId("removals-refused")).toHaveCount(0);
  await expectCleanSettingsHarness(api);
});

test("a long list stays inside the notice and can be scrolled with the keyboard", async ({ page }) => {
  const many = Array.from({ length: 40 }, (_, n) => removal(`person${n}@example.com`, "waiting", `Org ${n}`, n + 1));
  const api = await open(page, "admin", { "/user-groups": USERS, "/user-groups/removals": many });
  const list = page.getByTestId("removals-waiting").getByRole("list");
  expect((await list.boundingBox()).height).toBeLessThanOrEqual(192);
  await list.focus();
  await page.keyboard.press("End");
  await expect.poll(() => list.evaluate((node) => node.scrollTop)).toBeGreaterThan(0);
  await expectCleanSettingsHarness(api);
});
