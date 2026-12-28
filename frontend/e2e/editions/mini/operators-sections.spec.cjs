const { test, expect } = require("@playwright/test");
const {
  authenticate, capture, expectCleanHarness, expectNoHorizontalOverflow, installApiFixtures,
} = require("../../support/fixtures.cjs");

// The Operators page holds the access screens CMP keeps in Settings > User Groups: each has its own
// address, survives Back and Forward, and works without OrcaHub.

const sections = (page) => page.getByRole("navigation", { name: "Operators sections" });
const link = (page, name) => sections(page).getByRole("link", { name: new RegExp(`^${name}`) });

async function open(page, role, path = "/operators", options = {}) {
  await authenticate(page.context(), role);
  const api = await installApiFixtures(page, role, { ...options, mini: { pages: true, ...options.mini } });
  await page.goto(path);
  await expect(page.getByRole("heading", { level: 1, name: "Operators" })).toBeVisible({ timeout: 20_000 });
  return api;
}

for (const role of ["admin", "partner"]) {
  test(`${role} moves between the sections by address, click and history`, async ({ page }, testInfo) => {
    const api = await open(page, role, "/operators?section=organizations");
    await expect(link(page, "Organizations")).toHaveAttribute("aria-current", /.+/);
    await expect(page.getByTestId("mini-organizations-table")).toBeVisible();

    await link(page, "Access Policies").click();
    await expect(page).toHaveURL(/\/operators\?section=policies$/);
    await expect(page.getByRole("heading", { name: "No access policies yet" })).toBeVisible();
    await link(page, "Access Requests").click();
    await expect(page).toHaveURL(/\/operators\?section=requests$/);
    await expect(page.getByRole("heading", { name: "No access requests" })).toBeVisible();
    await link(page, "Operators").click();
    await expect(page).toHaveURL(/\/operators$/);
    await expect(page.getByTestId("mini-operators-table")).toBeVisible();

    await page.goBack();
    await expect(page.getByRole("heading", { name: "No access requests" })).toBeVisible();
    await page.goBack();
    await page.goBack();
    await expect(page.getByTestId("mini-organizations-table")).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, `${role}-organizations`);
    await expectCleanHarness(api);
  });
}

test("an unknown section opens the operators and is not reflected", async ({ page }) => {
  const api = await open(page, "admin", `/operators?section=${encodeURIComponent('"><img src=x onerror=alert(1)>')}`);
  await expect(page.getByTestId("mini-operators-table")).toBeVisible();
  await expect(page.locator("img[src=x]")).toHaveCount(0);
  await expectCleanHarness(api);
});

test("the switcher counts the requests that wait for an answer", async ({ page }) => {
  const request = (id, state) => ({
    id, cluster_id: "cluster-a", requester_email: "bob@e2e.invalid", match_code: "K7 42", state, level: null,
    created_at: "2026-12-27T09:00:00Z", expires_at: "2027-01-10T09:00:00Z", organizations: [], has_view_only: false,
    reason: null, outcome: null, roster_push: null, invitation_expires_at: null, slow: false, can_retry: false,
  });
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner", { mini: { pages: true } });
  await page.route(/\/api\/v1\/cluster-access\/to-answer$/, (route) => route.fulfill({
    json: { requests: [request("11111111-1111-4111-8111-111111111111", "pending")], viewers: [] },
  }));
  await page.goto("/operators");
  await expect(link(page, "Access Requests")).toContainText("1", { timeout: 20_000 });
  await expect(link(page, "Access Requests")).toContainText("request needs an answer");
});

test("a policy is made for a local organization, without asking OrcaHub", async ({ page }, testInfo) => {
  const api = await open(page, "admin", "/operators?section=policies");
  const created = [];
  await page.route(/\/api\/v1\/tenant-access\/policies$/, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    created.push(route.request().postDataJSON());
    return route.fulfill({ status: 201, json: { id: 5, ...route.request().postDataJSON(), assignments_count: 0 } });
  });
  await page.getByRole("button", { name: "Create Policy" }).first().click();
  const dialog = page.getByRole("dialog", { name: "Create Policy" });
  await dialog.getByLabel("Policy Name").fill("Read only shop");
  await dialog.getByLabel(/^Organization/).click();
  await page.getByRole("option", { name: "Acme Hosting" }).click();
  await capture(page, testInfo, "create-policy");
  expect(api.requests.some(({ path }) => path.startsWith("/integrations"))).toBe(false);
});

test("a phone shows every section and no sideways scroll", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const api = await open(page, "admin", "/operators?section=organizations");
  for (const name of ["Operators", "Organizations", "Access Policies", "Access Requests"]) await expect(link(page, name)).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "phone");
  await expectCleanHarness(api);
});
