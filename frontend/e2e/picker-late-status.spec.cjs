const { test, expect } = require("@playwright/test");
const { authenticate, expectCleanHarness, installApiFixtures } = require("./support/fixtures.cjs");

// A cluster list opened before the reachability answer arrives. Rows keep their order, name and
// place, so a click lands where it was aimed, while their state follows the answer.

const FLEET = [
  { name: "cluster-a", display_name: "Alpha", status: "offline", reason: "Cluster did not answer." },
  { name: "cluster-b", display_name: "Bravo", status: "not_authorized", reason: "Trust is not set up." },
  { name: "cluster-c", display_name: "Charlie", status: "online", reason: null },
];

function availability(fleet) {
  const now = new Date().toISOString();
  return {
    clusters: fleet.map((cluster) => ({
      ...cluster,
      endpoint: `https://${cluster.name}.invalid:8443`,
      reason_code: cluster.status === "online" ? "ok" : "unreachable",
      node_type: "lxd",
      checked_at: now,
      available: cluster.status === "online",
    })),
    online_count: fleet.filter((cluster) => cluster.status === "online").length,
    total_count: fleet.length,
    source: "probe",
    generated_at: now,
  };
}

async function openBeforeTheAnswer(page, fleet = FLEET) {
  await authenticate(page.context(), "admin");
  const api = await installApiFixtures(page, "admin", { snapshotInstancePage: true, instanceCreatePage: true });
  let answer;
  const held = new Promise((resolve) => { answer = resolve; });
  await page.route("**/api/v1/nodes/names", (route) => route.fulfill({ json: fleet.map((cluster) => cluster.name) }));
  await page.route("**/api/v1/nodes/availability*", async (route) => {
    await held;
    await route.fulfill({ json: availability(fleet) });
  });
  await page.goto("/inventory/instances/create");
  const picker = page.getByLabel("Cluster *", { exact: true });
  await picker.click();
  const options = page.getByRole("option");
  await expect(options).toHaveCount(fleet.length);
  return { api, answer, picker, options };
}

const firstLines = (options) => options.evaluateAll((rows) => rows.map((row) => row.querySelector("p").textContent));
const tops = (options) => options.evaluateAll(async (rows) => {
  // The list slides in when it opens, so wait for that before measuring.
  await Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => {})));
  return rows.map((row) => Math.round(row.getBoundingClientRect().top));
});

test("an open list takes the state that arrives late and keeps every row in place", async ({ page }) => {
  const { api, answer, picker, options } = await openBeforeTheAnswer(page);
  await expect(options.filter({ hasText: /Online|Offline/ })).toHaveCount(0);
  const names = await firstLines(options);
  const before = await tops(options);

  answer();
  await expect(options.nth(0)).toContainText("Offline");
  await expect(options.nth(1)).toContainText("Pending Trust");
  await expect(options.nth(2)).toContainText("Online");
  expect(await firstLines(options), "the same names in the same order").toEqual(names);
  expect(await tops(options), "no row moved").toEqual(before);

  // A cluster the form must refuse is refused as soon as that is known.
  await expect(options.nth(1)).toHaveAttribute("aria-disabled", "true");

  // The next opening shows the full rows, reachable clusters first, and says why one is refused.
  await page.keyboard.press("Escape");
  await expect(picker).toHaveAttribute("aria-expanded", "false");
  await picker.click();
  await expect.poll(() => firstLines(options)).toEqual(["Charlie", "Bravo", "Alpha"]);
  await expect(options.nth(1)).toContainText("Trust is not set up.");
  expectCleanHarness(api);
});

test("the row chosen by keyboard stays chosen when its state arrives", async ({ page }) => {
  const { answer, picker, options } = await openBeforeTheAnswer(page);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  await expect(options.nth(2)).toHaveAttribute("aria-selected", "true");

  answer();
  await expect(options.nth(2)).toContainText("Online");
  await expect(options.nth(2)).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Enter");
  await expect(picker).toContainText("Charlie");
});

test("a search finds a state and a display name that arrived late", async ({ page }) => {
  const many = Array.from({ length: 8 }, (_, index) => ({
    name: `site-${index}`,
    display_name: index === 5 ? "Harbour" : `Site ${index}`,
    status: index === 3 ? "offline" : "online",
    reason: index === 3 ? "Cluster did not answer." : null,
  }));
  const { answer, options } = await openBeforeTheAnswer(page, many);
  answer();
  await expect(options.nth(3)).toContainText("Offline");
  const search = page.getByPlaceholder("Search clusters…");
  await search.fill("offline");
  await expect(options).toHaveCount(1);
  await expect(options.first()).toContainText("site-3");
  await search.fill("harbour");
  await expect(options.first()).toContainText("site-5");
});
