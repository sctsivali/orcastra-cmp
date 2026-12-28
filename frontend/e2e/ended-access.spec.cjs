const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow } = require("./support/fixtures.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");

// Settings > User Groups says when a key or certificate of a removed person still works, and why.

const USERS = [
  { user_email: "alice@example.com", role: "partner", organizations: [{ id: 3, name: "Acme", slug: "acme", role: "partner" }] },
];
const ending = (user_email, fields) => ({
  user_email, organization_id: 3, organization_name: "Acme", state: "waiting", reason: null, clusters: ["lab"],
  keys: [], requested_at: "2026-12-26T09:30:00Z", ...fields,
});

async function open(page, role, reads) {
  await authenticate(page.context(), role);
  const api = await installSettingsFixtures(page, role, { reads });
  await page.goto("/settings/user-groups");
  await expect(page.getByRole("heading", { name: "Assigned Users" })).toBeVisible();
  return api;
}

for (const role of ["admin", "partner"]) {
  test(`${role} sees which connection key needs a new secret and what does not answer`, async ({ page }, testInfo) => {
    const api = await open(page, role, {
      "/user-groups": USERS,
      "/user-groups/ended-access": [
        ending("citra@example.com", { state: "kept", reason: "connection_key", keys: ["OrcaHub production"], clusters: ["lab", "edge"] }),
        ending("citra@example.com", { reason: "cluster_unreachable", clusters: ["cluster-with-a-very-long-name-that-has-to-wrap-somewhere-01"] }),
        ending("dewi@example.com", { reason: "key_store_unavailable", organization_id: null, organization_name: null }),
        ending("eko@example.com", { reason: "role_unknown" }),
        ending("gita@example.com", { reason: "cluster_unregistered", clusters: ["old-lab"] }),
        ending("fajar@example.com", {}),
      ],
    });
    const kept = page.getByTestId("ended-access-kept");
    await expect(kept).toContainText("1 OrcaHub connection key needs a new secret");
    await expect(kept.getByRole("listitem")).toContainText("citra@example.com lost access to Acme on");
    await expect(kept.getByRole("link", { name: "API Keys" })).toHaveAttribute("href", "/settings/integrations");
    const stuck = page.getByTestId("ended-access-waiting");
    await expect(stuck).toContainText("Keys of 4 people who lost access may still work");
    await expect(stuck.getByRole("listitem")).toHaveCount(4);
    await expect(stuck).toContainText("has-to-wrap-somewhere-01 did not answer");
    await expect(stuck.getByRole("listitem").nth(1)).toContainText("dewi@example.com lost access on");
    await expect(stuck).toContainText("the identity provider did not answer");
    await expect(stuck).toContainText("old-lab is no longer registered here. Remove the certificate on that server");
    await expect(stuck).not.toContainText("fajar@example.com");
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, `${role}-ended-access`);
    await expectCleanSettingsHarness(api);
  });
}

test("an ending without trouble says nothing, and one that got stuck appears by itself", async ({ page }) => {
  await page.clock.install();
  const entries = [ending("citra@example.com", {})];
  const api = await open(page, "admin", { "/user-groups": USERS, "/user-groups/ended-access": entries });
  await expect(page.getByRole("cell", { name: "alice@example.com", exact: true })).toBeVisible();
  await expect(page.getByTestId("ended-access-waiting")).toHaveCount(0);
  entries[0] = ending("citra@example.com", { reason: "cluster_unreachable" });
  await page.clock.runFor(16_000);
  await expect(page.getByTestId("ended-access-waiting")).toContainText("lab did not answer");
  entries.length = 0;
  await page.clock.runFor(16_000);
  await expect(page.getByTestId("ended-access-waiting")).toHaveCount(0);
  await expectCleanSettingsHarness(api);
});

test("a list that cannot be read is not taken for an empty one", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installSettingsFixtures(page, "admin", { reads: { "/user-groups": USERS } });
  await page.route(/\/api\/v1\/user-groups\/ended-access$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.goto("/settings/user-groups");
  await expect(page.getByText("Could not read whether the keys of people who lost access have ended.")).toBeVisible({ timeout: 20_000 });
});

test("the removal dialog says that their keys stop working", async ({ page }) => {
  await open(page, "partner", { "/user-groups": USERS });
  await page.getByRole("button", { name: "Remove alice@example.com" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("The API keys and cluster certificates they made for clusters they lose stop working.");
});
