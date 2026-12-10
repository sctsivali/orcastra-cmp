const { test, expect } = require("@playwright/test");
const { NO_ROLE_VERDICT, authenticate, expectCleanHarness, installApiFixtures } = require("./support/fixtures.cjs");

// One identity provider serves several applications, so an account's groups claim also lists
// memberships that mean nothing here. The account menu names the account's Orcastra role, and the
// session that page JavaScript reads carries only the groups that map to one.

const FOREIGN = ["founding-100", "app-cloudinasia-wordpress", "app-partner-wowrack"];

async function openAccountMenu(page) {
  const trigger = page.getByRole("button", { name: "Account menu" });
  await expect(trigger).toBeVisible({ timeout: 20_000 });
  await trigger.click();
  const menu = page.getByRole("menu");
  await expect(menu).toBeVisible();
  return menu;
}

async function sessionGroups(page) {
  return page.evaluate(async () => {
    const session = await (await fetch("/api/auth/session")).json();
    return { groups: session.user.groups, roles: session.user.roles };
  });
}

for (const { role, groups, label, kept, path } of [
  { role: "tenant", groups: ["role_tenant", ...FOREIGN], label: "Tenant", kept: ["role_tenant"], path: "/technologies" },
  { role: "partner", groups: [...FOREIGN, "orcastra-partners"], label: "Partner", kept: ["orcastra-partners"], path: "/settings" },
  { role: "admin", groups: ["role_tenant", "founding-100", "role_admin"], label: "Admin", kept: ["role_tenant", "role_admin"], path: "/settings" },
]) {
  test(`the account menu names a ${role} by its Orcastra role, not its identity provider groups`, async ({ page }) => {
    await authenticate(page.context(), role, { groups });
    const api = await installApiFixtures(page, role);

    await page.goto(path);
    const menu = await openAccountMenu(page);

    // "Role: " is read to a screen reader only; the eye sees the label alone.
    await expect(menu.getByText(`Role: ${label}`, { exact: true })).toBeVisible();
    for (const name of [...FOREIGN, "role_", "orcastra-partners"]) {
      await expect(menu).not.toContainText(name);
    }
    expect(await sessionGroups(page)).toEqual({ groups: kept, roles: kept.filter((g) => g.startsWith("role_")) });
    // The server-rendered session is written into the page too.
    const html = await page.content();
    for (const name of FOREIGN) expect(html).not.toContain(name);

    await page.keyboard.press("Escape");
    await expect(menu).toBeHidden();
    await expect(page.getByRole("button", { name: "Account menu" })).toBeFocused();
    await expectCleanHarness(api);
  });
}

test("a groupless member the backend admits is named a Tenant", async ({ page }) => {
  await authenticate(page.context(), "tenant", { groups: FOREIGN });
  const api = await installApiFixtures(page, "tenant", {
    accessVerdict: { role: "tenant", has_role: true, blocked_reason: null, tenant_access: null },
  });

  await page.goto("/technologies");
  await expect(page.getByRole("heading", { level: 1, name: "Technologies" })).toBeVisible({ timeout: 20_000 });
  const menu = await openAccountMenu(page);

  await expect(menu).toContainText("Role: Tenant");
  for (const name of FOREIGN) await expect(menu).not.toContainText(name);
  expect(await sessionGroups(page)).toEqual({ groups: [], roles: [] });
  await expectCleanHarness(api);
});

test("a group named after an Object.prototype key grants no role in the browser", async ({ page }) => {
  await authenticate(page.context(), "tenant", { groups: ["constructor", "role_toString"] });
  await installApiFixtures(page, "tenant", { accessVerdict: NO_ROLE_VERDICT });

  await page.goto("/technologies");

  await expect(page.getByRole("heading", { name: "No role assigned yet" })).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("button", { name: "Account menu" })).toHaveCount(0);
});

test("the console's Role row reads the role, never a group name", async ({ page }) => {
  await authenticate(page.context(), "admin", { groups: ["founding-100", "role_admin"] });
  await installApiFixtures(page, "admin");
  await page.route("**/api/v1/console/**", (route) =>
    route.fulfill({
      json: {
        instance_name: "vm-a", instance_type: "virtual-machine", host: "cluster-a", project: "default",
        text_console: true, graphics_console: false, state: "Running", sessions: [],
      },
    }),
  );
  const connect = (socket) => {
    let answered = false;
    socket.onMessage(() => {
      if (answered) return;
      answered = true;
      socket.send(JSON.stringify({ type: "session", session_id: "c0ffee00-75a2-4cdf-80b4-c27d64222ad0" }));
      socket.send(JSON.stringify({ type: "ready" }));
    });
  };
  await page.routeWebSocket(/\/api\/v1\/terminal\/ws\//, connect);
  await page.routeWebSocket(/\/api\/v1\/console\/.*ws/, connect);

  await page.goto("/console/e2e?instance=vm-a&host=cluster-a&project=default&type=virtual-machine&tab=text&continuation=1", {
    waitUntil: "domcontentloaded",
  });
  await page.getByRole("button", { name: "Expand panel" }).click();

  const roleRow = page.getByText("Role", { exact: true }).locator("..");
  await expect(roleRow).toContainText("Admin");
  await expect(roleRow).not.toContainText("ounding");
});
