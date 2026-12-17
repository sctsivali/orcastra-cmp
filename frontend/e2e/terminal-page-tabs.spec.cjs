const { test, expect } = require("@playwright/test");
const { authenticate, expectNoHorizontalOverflow, installApiFixtures } = require("./support/fixtures.cjs");

// The terminal opened in its own tab (/terminal/[id]) has the floating window's Files and
// Credentials as tabs. A switch keeps the shell's one session, the address bar keeps the tab, and a
// tab the deployment or the person cannot use is never offered.

const PATH = "/terminal/e2e?instance=ct-a&host=cluster-a&project=default";

async function openTerminal(page, context, systemSettings) {
  await authenticate(context, "admin");
  const state = await installApiFixtures(page, "admin", { systemSettings });
  await page.route("**/api/v1/console/**", (route) =>
    route.fulfill({
      json: {
        instance_name: "ct-a", instance_type: "container", host: "cluster-a", project: "default",
        text_console: true, graphics_console: false, state: "Running", sessions: [],
      },
    }),
  );
  // The explorer's reads: a listing of /root, so the pane has something to keep across a switch.
  state.fileReads = [];
  await page.route("**/api/v1/instance-files/**", async (route) => {
    const url = new URL(route.request().url());
    state.fileReads.push(url.pathname);
    if (url.pathname.endsWith("/list")) {
      return route.fulfill({
        json: { path: "/root", entries: [], truncated: false, dropped: 0, stale_uploads: [], free_bytes: null, total_bytes: null },
      });
    }
    return route.fulfill({ status: 503, json: { detail: "Fixture explorer read" } });
  });
  const sockets = [];
  await page.routeWebSocket(/\/api\/v1\/terminal\/ws\//, (socket) => {
    sockets.push(socket);
    socket.onMessage(() => {
      socket.send(JSON.stringify({ type: "session", session_id: "s-1" }));
      socket.send(JSON.stringify({ type: "ready" }));
    });
  });
  return { state, sockets };
}

const tabs = (page) => page.getByRole("tablist", { name: "Console views" });

test("Files is a tab beside the shell, and switching keeps the shell's session", async ({ page, context }) => {
  const { sockets, state } = await openTerminal(page, context, { guest_credentials_enabled: false });
  await page.goto(PATH, { waitUntil: "domcontentloaded" });
  await expect(page.getByText("Connected").first()).toBeVisible({ timeout: 30_000 });
  await expect(tabs(page).getByRole("tab")).toHaveCount(2);
  await expect(tabs(page).getByRole("tab", { name: "Terminal" })).toHaveAttribute("aria-selected", "true");
  await expect(tabs(page).getByRole("tab", { name: "Credentials" })).toHaveCount(0);

  await tabs(page).getByRole("tab", { name: "Files" }).click();
  await expect(page).toHaveURL(/[?&]tab=files(&|$)/);
  await expect.poll(() => state.fileReads.length).toBeGreaterThan(0);
  // The shell's toolbar belongs to the shell.
  await expect(page.getByRole("button", { name: "Reconnect" })).toHaveCount(0);

  await tabs(page).getByRole("tab", { name: "Terminal" }).click();
  await expect(page).not.toHaveURL(/tab=/);
  await expect(page.locator(".xterm")).toBeVisible();
  expect(sockets.length, "the shell kept its one socket").toBe(1);
  await expectNoHorizontalOverflow(page);
});

test("a pane that breaks stays in its tab and the shell keeps running", async ({ page, context }) => {
  const { sockets } = await openTerminal(page, context, { guest_credentials_enabled: false });
  // A listing missing its fields, as a broken or mismatched backend might send.
  await page.route("**/api/v1/instance-files/**", (route) => route.fulfill({ json: { path: "/root" } }));
  await page.goto(PATH, { waitUntil: "domcontentloaded" });
  await expect(page.getByText("Connected").first()).toBeVisible({ timeout: 30_000 });
  await tabs(page).getByRole("tab", { name: "Files" }).click();
  await expect(page.getByText("Files stopped working")).toBeVisible();
  await tabs(page).getByRole("tab", { name: "Terminal" }).click();
  await expect(page.locator(".xterm")).toBeVisible();
  await expect(page.getByText("Something went wrong")).toHaveCount(0);
  expect(sockets.length, "the shell was never torn down").toBe(1);
});

test("a link to a tab the deployment has turned off opens the shell", async ({ page, context }) => {
  await openTerminal(page, context, { guest_credentials_enabled: false });
  await page.goto(`${PATH}&tab=credentials`, { waitUntil: "domcontentloaded" });
  await expect(tabs(page).getByRole("tab", { name: "Terminal" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator(".xterm")).toBeVisible({ timeout: 30_000 });
});

test("a reload keeps the tab in front", async ({ page, context }) => {
  const { state } = await openTerminal(page, context, {});
  await page.goto(`${PATH}&tab=files`, { waitUntil: "domcontentloaded" });
  await expect(tabs(page).getByRole("tab", { name: "Files" })).toHaveAttribute("aria-selected", "true");
  await expect(tabs(page).getByRole("tab", { name: "Credentials" })).toBeVisible();
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(tabs(page).getByRole("tab", { name: "Files" })).toHaveAttribute("aria-selected", "true");
  await expect.poll(() => state.fileReads.length).toBeGreaterThan(0);
});

test("with both panels off there is no tab strip at all", async ({ page, context }) => {
  await openTerminal(page, context, { instance_files_enabled: false, guest_credentials_enabled: false });
  await page.goto(PATH, { waitUntil: "domcontentloaded" });
  await expect(page.locator(".xterm")).toBeVisible({ timeout: 30_000 });
  await expect(tabs(page)).toHaveCount(0);
});

test("at phone width the tabs fit without sideways scroll", async ({ page, context }) => {
  await page.setViewportSize({ width: 375, height: 760 });
  await openTerminal(page, context, {});
  await page.goto(PATH, { waitUntil: "domcontentloaded" });
  await expect(tabs(page).getByRole("tab")).toHaveCount(3);
  await expectNoHorizontalOverflow(page);
});
