const { test, expect } = require("@playwright/test");
const { authenticate } = require("./support/fixtures.cjs");
const { installInventoryHardeningFixtures } = require("./support/inventory-hardening-fixtures.cjs");

// Every menu opens on data: the lists behind the other menus are read while the browser is idle, one
// at a time, and a list may be shown old with its true age while it is read again.

const volumes = { total: 0, volumes: [], nodes: ["blizzard"], unreachable_nodes: [], collected_at: new Date().toISOString() };

async function record(page, { status = 200, headers = {}, delay = 60 } = {}) {
  const calls = [];
  let open = 0;
  let most = 0;
  // Everything the warm-up asks for is answered here; the page's own reads keep their fixtures.
  await page.route(/\/api\/v1\/(networks|network-acls|ipam|profiles|images|snapshots|storage\/pools|server|identities|groups|regions|tasks|migrations)/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    calls.push({ path: url.pathname.replace("/api/v1", ""), query: url.search, cache: request.headers()["cache-control"] ?? null });
    open += 1;
    most = Math.max(most, open);
    await new Promise((resolve) => setTimeout(resolve, delay));
    open -= 1;
    await route.fulfill({ status, headers, json: url.pathname.endsWith("/images") ? [] : { total: 0, items: [], networks: [], nodes: [], tasks: [], unreachable_nodes: [] } });
  });
  await page.route(/\/api\/v1\/storage\/volumes(\?|$)/, (route) => {
    calls.push({ path: "/storage/volumes", query: new URL(route.request().url()).search, cache: route.request().headers()["cache-control"] ?? null });
    return route.fulfill({ headers: { "X-Orcastra-Cache": "hit", "X-Orcastra-Cache-Age": "2400" }, json: volumes });
  });
  return { calls, most: () => most };
}

test("an idle page reads the other menus once, in turn, and never asks for fresh data", async ({ page, context }) => {
  await authenticate(context, "partner", { idleWarmUp: true });
  await installInventoryHardeningFixtures(page, "partner");
  const seen = await record(page);
  await page.goto("/inventory/storage-volumes");
  await expect.poll(() => seen.calls.some((call) => call.path === "/networks"), { timeout: 25_000 }).toBe(true);
  await expect.poll(() => seen.calls.some((call) => call.path === "/ipam"), { timeout: 25_000 }).toBe(true);
  const networks = seen.calls.filter((call) => call.path === "/networks");
  expect(networks).toHaveLength(1);
  expect(networks[0].cache, "a whole-fleet configuration list may be an hour old").toBe("max-stale=3600");
  expect(seen.calls.every((call) => !call.query.includes("fresh=true"))).toBe(true);
  // Everything left is read by now: the endpoints without a response cache wait for a hover.
  await expect.poll(() => seen.calls.some((call) => call.path.startsWith("/regions")), { timeout: 25_000 }).toBe(true);
  expect(seen.calls.filter((call) => /^\/(server|identities|groups)/.test(call.path))).toHaveLength(0);
  expect(seen.most(), "one menu at a time; a menu may need two reads").toBeLessThanOrEqual(2);
});

test("reloading the page does not read the other menus again", async ({ page, context }) => {
  await authenticate(context, "partner", { idleWarmUp: true });
  await installInventoryHardeningFixtures(page, "partner");
  const seen = await record(page);
  await page.goto("/inventory/storage-volumes");
  await expect.poll(() => seen.calls.some((call) => call.path.startsWith("/regions")), { timeout: 25_000 }).toBe(true);
  const read = () => seen.calls.filter((call) => /^\/(networks|ipam|profiles|images|snapshots)$/.test(call.path)).length;
  const before = read();
  expect(before).toBeGreaterThan(0);
  await page.reload();
  await page.waitForTimeout(12_000);
  expect(read(), "the server still holds these lists").toBe(before);
});

test("hiding and showing the tab during a read keeps one read at a time", async ({ page, context }) => {
  await authenticate(context, "partner", { idleWarmUp: true });
  await installInventoryHardeningFixtures(page, "partner");
  const seen = await record(page, { delay: 6_000 });
  await page.addInitScript(() => {
    let state = "visible";
    Object.defineProperty(document, "visibilityState", { get: () => state });
    window.showTab = (shown) => {
      state = shown ? "visible" : "hidden";
      document.dispatchEvent(new Event("visibilitychange"));
    };
  });
  await page.goto("/inventory/storage-volumes");
  const warmed = () => seen.calls.filter((call) => !/^\/(storage\/volumes|tasks)/.test(call.path));
  await expect.poll(() => warmed().length, { timeout: 25_000 }).toBeGreaterThan(0);
  for (let i = 0; i < 3; i += 1) {
    await page.evaluate(() => { window.showTab(false); window.showTab(true); });
  }
  await expect.poll(() => new Set(warmed().map((call) => call.path)).size, { timeout: 25_000 }).toBeGreaterThan(1);
  expect(seen.most()).toBeLessThanOrEqual(2);
});

test("a rate limit ends the idle reads", async ({ page, context }) => {
  await authenticate(context, "partner", { idleWarmUp: true });
  await installInventoryHardeningFixtures(page, "partner");
  const seen = await record(page, { status: 429, headers: { "Retry-After": "30" } });
  await page.goto("/inventory/storage-volumes");
  const others = () => seen.calls.filter((call) => call.path !== "/storage/volumes" && !call.path.startsWith("/tasks"));
  await expect.poll(() => others().length, { timeout: 25_000 }).toBeGreaterThan(0);
  const paths = () => new Set(others().map((call) => call.path)).size;
  const stoppedAt = paths();
  await page.waitForTimeout(6_000);
  expect(paths()).toBe(stoppedAt);
});

test("a saved-data connection gets no idle reads", async ({ page, context }) => {
  await authenticate(context, "partner");
  await installInventoryHardeningFixtures(page, "partner");
  const seen = await record(page);
  await page.goto("/inventory/storage-volumes");
  await page.waitForTimeout(8_000);
  expect(seen.calls.filter((call) => call.path === "/networks" || call.path === "/ipam")).toHaveLength(0);
});

test("a list served from the cache states when the clusters were read", async ({ page, context }) => {
  await authenticate(context, "partner");
  await installInventoryHardeningFixtures(page, "partner");
  await record(page);
  await page.goto("/inventory/storage-volumes");
  const age = page.getByText(/40m ago|40 min/).first();
  // A phone has no room for the label and keeps the time on the refresh button.
  if (page.viewportSize().width < 640) await expect(age).toBeAttached();
  else await expect(age).toBeVisible();
});
