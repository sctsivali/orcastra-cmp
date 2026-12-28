const { test, expect } = require("@playwright/test");
const {
  authenticate,
  capture,
  expectNoHorizontalOverflow,
  installApiFixtures,
} = require("./support/fixtures.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");
const { SCENE, FALLBACK, SHOWN, installBranding, hint, visibleScenes, expectDecorative, expectFitted } = require("./support/illustrations.cjs");

// Every message that stands in for a page, a tab or a main table carries a scene: nothing there,
// nothing matched, all clear, could not be read, and no such page. The structural guard
// (check-illustrations.mjs) finds a message without one; these tests prove the right one shows.

/** The empty-state block a title heads. */
function message(page, title) {
  return page.locator("div.text-center").filter({ has: page.getByRole("heading", { name: title, exact: true }) }).filter({ visible: true }).last();
}

async function sceneOf(page, title) {
  const block = message(page, title);
  await expect(block).toBeVisible({ timeout: 20_000 });
  const scene = block.locator(SCENE);
  await expect(scene, `"${title}" has one scene`).toHaveCount(1);
  await expect(scene).toBeVisible();
  const [s, h] = [await scene.boundingBox(), await block.getByRole("heading", { name: title, exact: true }).boundingBox()];
  expect(s.y + s.height, `"${title}": the scene sits above its heading`).toBeLessThanOrEqual(h.y + 1);
  await expectDecorative(page);
  await expectFitted(page);
  await expectNoHorizontalOverflow(page);
  return scene.innerHTML();
}

const json = (body, status = 200) => (route) => route.request().method() === "GET" ? route.fulfill({ status, json: body }) : route.fallback();

const EXPIRED_KEY = {
  id: "k-1", name: "alpha", node: "cluster-a", project: "default", auth_level: "read-only", created_at: "2026-11-01T00:00:00Z",
  expires_at: "2026-12-01T00:00:00Z", is_expired: true, identity_id: "id-1", group_name: "g", fingerprint: "ab12", engine: "lxd",
};

const noSession = { id: 1, session_id: "s-1", event_type: "disconnect", instance_name: "web-1", host: "cluster-a", project: "default",
  protocol: "websocket-terminal", user_id: "u", user_email: "partner@e2e.invalid", user_role: "partner", duration_seconds: 60,
  download_bytes: 1, upload_bytes: 1, is_break_glass: false, end_reason: null, created_at: "2026-12-15T10:00:00Z" };

test("Sessions: nothing open, no history, no match and a failed read each have their scene", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  await installBranding(page, "partner", SHOWN);
  let active = json([]);
  let logs = [];
  await page.route(/\/console\/sessions\/active/, (route) => active(route));
  await page.route(/\/console\/sessions\/audit/, (route) => json({ logs, total: logs.length, has_more: false })(route));

  await page.goto("/inventory/sessions");
  const none = await sceneOf(page, "No active sessions");
  await capture(page, testInfo, "sessions-none");
  await page.getByRole("tab", { name: /History/ }).click();
  const history = await sceneOf(page, "No session history");
  expect(history).not.toBe(none);

  logs = [noSession];
  await page.reload();
  await page.getByRole("tab", { name: /History/ }).click();
  await expect(page.getByRole("row", { name: /web-1/ })).toBeVisible({ timeout: 20_000 });
  await page.getByPlaceholder(/Search/).filter({ visible: true }).fill("no-such-instance");
  const noMatch = await sceneOf(page, "No matching entries");
  expect([none, history]).not.toContain(noMatch);
  await capture(page, testInfo, "sessions-no-match");

  active = json({ detail: "Fixture backend busy" }, 503);
  await page.goto("/inventory/sessions");
  const block = page.locator("div.text-center").filter({ has: page.getByRole("button", { name: "Retry", exact: true }) });
  await expect(block.locator(SCENE)).toBeVisible({ timeout: 20_000 });
  expect(await block.locator(SCENE).innerHTML()).not.toBe(none);
});

test("My Keys: an empty tab and a search with no match read differently, and hidden scenes give the icon back", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  const branding = await installBranding(page, "partner", SHOWN);
  await page.route(/\/api\/v1\/my-keys(\?.*)?$/, json({ keys: [EXPIRED_KEY], total: 1 }));
  await page.route(/\/api\/v1\/my-keys\/.*last-used/, json({ items: [] }));

  await page.goto("/my-keys");
  const tab = await sceneOf(page, "No keys found");
  await expect(page.getByText("No key on this tab. The other tabs may still have some.")).toBeVisible();
  await capture(page, testInfo, "keys-empty-tab");
  await page.getByPlaceholder(/Search/).filter({ visible: true }).fill("zzz");
  await expect(page.getByText("Try adjusting your search or filters")).toBeVisible();
  expect(await sceneOf(page, "No keys found")).not.toBe(tab);

  branding.organization = { illustrations: "hide" };
  branding.revision += 1;
  await hint(page.context(), "hide");
  await page.goto("/my-keys");
  await expect(message(page, "No keys found")).toBeVisible({ timeout: 20_000 });
  await expect(page.locator("html")).toHaveAttribute("data-illustrations", "hide");
  expect(await visibleScenes(page)).toBe(0);
  await expect(message(page, "No keys found").locator(`${FALLBACK} svg`)).toBeVisible();
});

test("Warnings: every healthy tab is all clear, and a filter or a failed assessment never is", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  await installBranding(page, "partner", SHOWN);

  await page.goto("/inventory/warnings");
  const clear = await sceneOf(page, "No warnings found");
  await capture(page, testInfo, "warnings-clear");
  await page.getByRole("tab", { name: /Cert/ }).click();
  expect(await sceneOf(page, "No certificate issues found")).toBe(clear);
  await page.getByRole("tab", { name: /Offline/ }).click();
  expect(await sceneOf(page, "No connectivity issues detected")).toBe(clear);

  await page.getByRole("tab", { name: /Platform/ }).click();
  await page.getByPlaceholder(/Search/).filter({ visible: true }).fill("no-such-warning");
  expect(await sceneOf(page, "No warning matches the current filters.")).not.toBe(clear);
});

test("Tasks: an empty range draws the queue", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  await installBranding(page, "partner", SHOWN);
  await page.route(/\/api\/v1\/tasks(\?.*)?$/, json({ tasks: [], total: 0, limit: 100, offset: 0, has_more: false, counts: {}, facets: {} }));
  await page.goto("/inventory/operations");
  await sceneOf(page, "No tasks in this range");
  await capture(page, testInfo, "tasks-empty");
});

test("Settings: the Account cards and Units carry a small scene beside their title", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  const api = await installSettingsFixtures(page, "partner");
  api.organization.settings = { illustrations: "show" };
  const card = async (title) => {
    const header = page.locator(".illo-card").filter({ has: page.getByText(title, { exact: true }) });
    const scene = header.locator(SCENE);
    await expect(scene, `${title} has its scene`).toBeVisible({ timeout: 20_000 });
    expect((await scene.boundingBox()).width, `${title}: the small size`).toBe(88);
    return scene.innerHTML();
  };

  await page.goto("/settings/account");
  const seen = [];
  for (const title of ["Profile", "Sign-In Activity", "My Activity", "Console and Terminal Sessions"]) seen.push(await card(title));
  seen.push(await sceneOf(page, "No sign-in recorded yet"));
  expect(new Set(seen).size, "a card and its message never repeat a scene").toBeGreaterThanOrEqual(4);
  await expectFitted(page);
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "account-cards");

  await page.goto("/settings");
  await card("Units");
  await expectFitted(page);
  await capture(page, testInfo, "units-card");
  await expectCleanSettingsHarness(api);
});

test("an address no page answers says so inside the console, with a 404 and a way home", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner", { monitoringInstanceList: true });
  await installBranding(page, "partner", SHOWN);
  const problems = [];
  page.on("console", (entry) => { if (/Content Security Policy|hydrat/i.test(entry.text())) problems.push(entry.text()); });
  page.on("pageerror", (error) => problems.push(error.message));

  for (const path of ["/no/such/place", "/inventory/nope", "/settings/not-a-tab"]) {
    const response = await page.goto(path);
    expect(response.status(), path).toBe(404);
    expect(response.headers()["content-security-policy"], `${path} keeps the page policy`).toContain("'nonce-");
    const nonce = /'nonce-([^']+)'/.exec(response.headers()["content-security-policy"])[1];
    const scripts = (await response.text()).match(/<script\b[^>]*>/g) ?? [];
    expect(scripts.length).toBeGreaterThan(0);
    for (const tag of scripts) expect(tag, `${path}: a script without the nonce would not run`).toContain(`nonce="${nonce}"`);
    await expect(page.getByRole("heading", { name: "Page Not Found", exact: true })).toBeVisible({ timeout: 20_000 });
    expect(new URL(page.url()).pathname, "the address stays as typed").toBe(path);
    await expect.poll(() => visibleScenes(page)).toBe(1);
    await expectDecorative(page);
    await expectNoHorizontalOverflow(page);
  }
  await capture(page, testInfo, "not-found");
  await page.getByRole("link", { name: "Back to Home", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("heading", { name: "Page Not Found", exact: true })).toHaveCount(0);
  expect(problems).toEqual([]);
});

test("signed out, an unknown address goes to sign-in, and an unknown sign-in address says so", async ({ page }) => {
  const away = await page.request.get("/no/such/place", { maxRedirects: 0 });
  expect(away.status()).toBeGreaterThanOrEqual(300);
  expect(away.status()).toBeLessThan(400);
  expect(away.headers().location).toContain("/auth/signin");

  await hint(page.context(), "hide");
  const response = await page.goto("/auth/no-such-step");
  expect(response.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page Not Found", exact: true })).toBeVisible();
  expect(await visibleScenes(page)).toBe(0);
  await expect(page.locator(`${FALLBACK} svg`)).toBeVisible();
});
