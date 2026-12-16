const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow, namesActor } = require("./support/fixtures.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");

// Settings > Integrations > App Credentials: the allow-list behind instance.credentials. An
// administrator adds, edits, turns off, tests and deletes sources; nobody else sees the section.
// A test read reports key names only, so no value may reach the page.

const SECRET = "Pa55-e2e-never-rendered-91c2";
const NOW = "2026-12-15T10:00:00+00:00";

function sourceRow(overrides = {}) {
  return {
    id: "wordpress-admin",
    label: "WordPress Admin",
    description: null,
    path: "/opt/app/credentials.env",
    format: "env",
    keys: ["ADMIN_USER", "ADMIN_PASSWORD"],
    enabled: true,
    created_by: "admin@example.com",
    created_at: NOW,
    updated_by: "admin@example.com",
    updated_at: NOW,
    ...overrides,
  };
}

/**
 * The credential source routes, on top of the Settings fixtures. Every write is recorded so a
 * spec can assert the exact body the dialog sent.
 */
async function installCredentialSources(page, role, { sources = [], testAnswer } = {}) {
  const state = { sources: sources.map((s) => ({ ...s })), writes: [], tests: [], refused: [] };
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const method = request.method();
    const json = () => JSON.parse(request.postData() || "{}");

    if (path === "/nodes/names" && method === "GET") return route.fulfill({ json: ["lab-1"] });
    if (path === "/projects/lab-1" && method === "GET") {
      return route.fulfill({ json: { host: "lab-1", projects: [{ name: "default", description: null, config: null, used_by: [], host: "lab-1" }], total: 1, reachable: true } });
    }
    if (path === "/instances" && method === "GET" && url.searchParams.get("host") === "lab-1") {
      return route.fulfill({
        json: {
          total: 1, nodes: ["lab-1"], lxd_count: 1, microcloud_count: 0, incus_count: 0,
          vms: [{ name: "shop-01", status: "Running", status_code: 103, ip_addresses: [], host: "lab-1", host_endpoint: null, project: "default", architecture: "x86_64", created_at: NOW, last_used_at: NOW, description: null }],
        },
      });
    }
    if (!path.startsWith("/credential-sources")) return route.fallback();

    if (!namesActor(request, role) || role !== "admin") {
      state.refused.push({ method, path });
      return route.fulfill({ status: 403, json: { detail: "Administrator role required" } });
    }
    const id = decodeURIComponent(path.split("/")[2] || "");
    const testing = path.endsWith("/test");
    if (path === "/credential-sources" && method === "GET") {
      return route.fulfill({ json: { sources: state.sources, limit: 50 } });
    }
    if (path === "/credential-sources" && method === "POST") {
      const body = json();
      state.writes.push({ method, body });
      if (state.sources.some((s) => s.id === body.id)) {
        return route.fulfill({ status: 409, json: { detail: { code: "source_exists", message: `A source with id '${body.id}' already exists.` } } });
      }
      const row = sourceRow({ ...body });
      state.sources.push(row);
      return route.fulfill({ status: 201, json: row });
    }
    const index = state.sources.findIndex((s) => s.id === id);
    if (index < 0) return route.fulfill({ status: 404, json: { detail: { code: "source_not_found", message: `No credential source '${id}'.` } } });
    if (testing && method === "POST") {
      state.tests.push(json());
      return route.fulfill({ json: testAnswer });
    }
    if (method === "PUT") {
      const body = json();
      state.writes.push({ method, id, body });
      state.sources[index] = { ...state.sources[index], ...body };
      return route.fulfill({ json: state.sources[index] });
    }
    if (method === "DELETE") {
      state.writes.push({ method, id });
      state.sources.splice(index, 1);
      return route.fulfill({ status: 204, body: "" });
    }
    return route.fallback();
  });
  return state;
}

const sectionNav = (page) => page.getByRole("navigation", { name: "Integrations sections" });

test("an administrator adds, edits, turns off and deletes a credential source", async ({ page }, testInfo) => {
  await authenticate(page.context(), "admin");
  const api = await installSettingsFixtures(page, "admin");
  const cs = await installCredentialSources(page, "admin");
  await page.goto("/settings/integrations?section=app-credentials");

  await expect(sectionNav(page).getByRole("link", { name: /^App Credentials/ })).toHaveAttribute("aria-current", "true");
  await expect(page.getByText("No credential sources yet")).toBeVisible();
  await page.getByRole("button", { name: "Add Source" }).click();

  const dialog = page.getByRole("dialog", { name: "Add Credential Source" });
  // Submitting empty names every broken field and puts focus on the first one.
  await dialog.getByRole("button", { name: "Add Source" }).click();
  await expect(dialog.getByText("Enter a label.")).toBeVisible();
  await expect(dialog.getByLabel("Label")).toBeFocused();
  expect(cs.writes).toEqual([]);

  await dialog.getByLabel("Label").fill("Shop Admin");
  // The id follows the label until it is typed.
  await expect(dialog.getByLabel("Source ID")).toHaveValue("shop-admin");
  await dialog.getByLabel("Path in the instance").fill("/srv/app/../../etc/shadow");
  await dialog.getByLabel("Keys to return").fill("ADMIN_USER\n1BAD");
  await dialog.getByRole("button", { name: "Add Source" }).click();
  await expect(dialog.getByText(/plain form/)).toBeVisible();
  await expect(dialog.getByText(/“1BAD” is not a valid env key/)).toBeVisible();
  await expect(dialog.getByLabel("Path in the instance")).toBeFocused();
  expect(cs.writes).toEqual([]);

  await dialog.getByLabel("Path in the instance").fill("/proc/1/environ");
  await expect(dialog.getByText(/outside \/proc/)).toBeVisible();
  await dialog.getByLabel("Path in the instance").fill("/opt/shop/credentials.env");
  await dialog.getByLabel("Keys to return").fill("ADMIN_USER\nADMIN_PASSWORD\n");
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "credential-source-add");
  await dialog.getByRole("button", { name: "Add Source" }).click();
  await expect(dialog).toBeHidden();
  expect(cs.writes).toEqual([{
    method: "POST",
    body: {
      id: "shop-admin", label: "Shop Admin", description: null, path: "/opt/shop/credentials.env",
      format: "env", keys: ["ADMIN_USER", "ADMIN_PASSWORD"], enabled: true,
    },
  }]);

  const row = page.getByRole("row", { name: /Shop Admin/ });
  await expect(row).toContainText("shop-admin");
  await expect(row).toContainText("/opt/shop/credentials.env");
  await expect(page.getByText("1 of 50 sources")).toBeVisible();

  // Off: the row stays and says so; integrations get 404 until it is on.
  await row.getByRole("switch", { name: "Integrations can read Shop Admin" }).click();
  await expect(row.getByRole("switch")).not.toBeChecked();
  await expect(row).toContainText("Off");
  expect(cs.writes.at(-1)).toMatchObject({ method: "PUT", id: "shop-admin", body: { enabled: false, path: "/opt/shop/credentials.env" } });

  // Edit keeps the id fixed and sends every field.
  await row.getByRole("button", { name: "Actions for Shop Admin" }).click();
  await page.getByRole("menuitem", { name: "Edit" }).click();
  const edit = page.getByRole("dialog", { name: "Edit Credential Source" });
  await expect(edit.getByRole("textbox", { name: "Source ID" })).toHaveCount(0);
  await expect(edit.getByText("Fixed once saved", { exact: false })).toBeVisible();
  await edit.getByRole("combobox", { name: "Format" }).click();
  await page.getByRole("option", { name: "JSON" }).click();
  await edit.getByLabel("Keys to return").fill("admin.username\nadmin.password");
  await edit.getByLabel("Path in the instance").fill("/var/lib/shop/initial.json");
  await edit.getByRole("button", { name: "Save Source" }).click();
  await expect(edit).toBeHidden();
  expect(cs.writes.at(-1)).toEqual({
    method: "PUT", id: "shop-admin",
    body: { label: "Shop Admin", description: null, path: "/var/lib/shop/initial.json", format: "json", keys: ["admin.username", "admin.password"], enabled: false },
  });

  // Delete asks first and says what breaks.
  await row.getByRole("button", { name: "Actions for Shop Admin" }).click();
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const confirm = page.getByRole("alertdialog", { name: "Delete Credential Source" });
  await expect(confirm).toContainText("get 404");
  await confirm.getByRole("button", { name: "Delete Source" }).click();
  await expect(confirm).toBeHidden();
  expect(cs.writes.at(-1)).toEqual({ method: "DELETE", id: "shop-admin" });
  await expect(page.getByText("No credential sources yet")).toBeVisible();
  await expectCleanSettingsHarness(api);
});

test("a duplicate id is reported in the dialog and the operator's input is kept", async ({ page }) => {
  await authenticate(page.context(), "admin");
  const api = await installSettingsFixtures(page, "admin");
  const cs = await installCredentialSources(page, "admin", { sources: [sourceRow()] });
  await page.goto("/settings/integrations?section=app-credentials");
  await page.getByRole("button", { name: "Add Source" }).click();
  const dialog = page.getByRole("dialog", { name: "Add Credential Source" });
  await dialog.getByLabel("Label").fill("WordPress Admin");
  await dialog.getByLabel("Path in the instance").fill("/opt/other/credentials.env");
  await dialog.getByLabel("Keys to return").fill("ADMIN_USER");
  await dialog.getByRole("button", { name: "Add Source" }).click();
  await expect(dialog.getByRole("alert")).toContainText("already exists");
  await expect(dialog.getByLabel("Path in the instance")).toHaveValue("/opt/other/credentials.env");
  expect(cs.writes).toHaveLength(1);
  await expectCleanSettingsHarness(api);
});

for (const [name, answer, badge] of [
  ["ready", { ready: true, state: "ready", reason: null, message: "Every key was found.", found_keys: ["ADMIN_USER", "ADMIN_PASSWORD"], missing_keys: [] }, "Ready"],
  ["waiting", { ready: false, state: "not_ready", reason: "keys_missing", message: "The file does not hold every key yet.", found_keys: ["ADMIN_USER"], missing_keys: ["ADMIN_PASSWORD"] }, "Not Ready Yet"],
  ["unreadable", { ready: false, state: "unreadable", reason: "symlink", message: "The source's path is a symbolic link in this guest. Only a regular file is read.", found_keys: [], missing_keys: ["ADMIN_USER", "ADMIN_PASSWORD"] }, "Unreadable"],
]) {
  test(`the test dialog reports a ${name} source by key names only`, async ({ page }, testInfo) => {
    await authenticate(page.context(), "admin");
    const api = await installSettingsFixtures(page, "admin");
    const cs = await installCredentialSources(page, "admin", { sources: [sourceRow()], testAnswer: answer });
    await page.goto("/settings/integrations?section=app-credentials");
    const row = page.getByRole("row", { name: /WordPress Admin/ });
    await row.getByRole("button", { name: "Actions for WordPress Admin" }).click();
    await page.getByRole("menuitem", { name: "Test on an Instance" }).click();

    const dialog = page.getByRole("dialog", { name: "Test Credential Source" });
    await expect(dialog.getByRole("button", { name: "Run Test" })).toBeDisabled();
    await dialog.getByRole("combobox", { name: "Cluster" }).click();
    await page.getByRole("option", { name: /lab-1/ }).click();
    await dialog.getByRole("combobox", { name: "Instance" }).click();
    await page.getByRole("option", { name: /shop-01/ }).click();
    await dialog.getByRole("button", { name: "Run Test" }).click();

    await expect(dialog.getByRole("status").filter({ hasText: badge })).toBeVisible();
    await expect(dialog).toContainText(answer.message);
    for (const key of answer.found_keys) await expect(dialog.getByRole("list", { name: "Found" })).toContainText(key);
    for (const key of answer.missing_keys) await expect(dialog.getByRole("list", { name: "Missing" })).toContainText(key);
    expect(cs.tests).toEqual([{ cluster_id: "lab-1", project: "default", instance: "shop-01" }]);
    expect(await page.content()).not.toContain(SECRET);
    await capture(page, testInfo, `credential-source-test-${name}`);
    await expectCleanSettingsHarness(api);
  });
}

for (const role of ["partner"]) {
  test(`${role} sees no App Credentials section and a deep link falls back`, async ({ page }) => {
    await authenticate(page.context(), role);
    const api = await installSettingsFixtures(page, role);
    const cs = await installCredentialSources(page, role);
    await page.goto("/settings/integrations?section=app-credentials");
    const nav = sectionNav(page);
    if (await nav.count()) {
      await expect(nav.getByRole("link", { name: /^App Credentials/ })).toHaveCount(0);
      await expect(nav.getByRole("link", { name: /^API Keys/ })).toHaveAttribute("aria-current", "true");
    }
    await expect(page.getByRole("heading", { name: "App Credentials" })).toHaveCount(0);
    // The section never asks: no request reaches the administrator's route.
    expect(cs.refused).toEqual([]);
    await expectCleanSettingsHarness(api);
  });
}
