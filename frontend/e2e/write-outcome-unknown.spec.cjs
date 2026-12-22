const { test, expect } = require("@playwright/test");
const { authenticate, expectCleanHarness, installApiFixtures, namesActor } = require("./support/fixtures.cjs");

// A cluster write whose answer never arrived (the backend's 504 when the cluster had not
// finished, the proxy route's 502 when it stopped waiting) may still land. The console says the
// write is still running and re-reads the list instead of reporting a failure the operator would
// retry into a second write.

const HOST = "cluster-a";
const NETWORK = {
  name: "qa-net", description: "", type: "bridge", managed: true, status: "Created",
  config: { "ipv4.address": "10.0.0.1/24" }, used_by: [], node: HOST, project: "default",
};
const PROFILE = {
  name: "qa-prof", description: "QA profile", config: {}, devices: {}, used_by: [], node: HOST, project: "default",
};

const VIEW = { entity_type: "project", url: "/1.0/projects/default", entitlement: "can_view" };
const HIDDEN = { entity_type: "instance", url: "/1.0/instances/hidden-vm", entitlement: "can_view" };
const GROUP = { name: "qa-group", description: "", identities: { tls: [], oidc: [] }, permissions: [VIEW, HIDDEN], node: HOST };

async function installWriteFixtures(page, role, { writeStatus, writeBody }) {
  const base = await installApiFixtures(page, role);
  const state = { base, writes: [], reads: [], refused: [] };
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const owned = [
      "/nodes/names", "/projects/cluster-a", "/networks", "/networks/qa-net", "/networks/qa-net/state",
      "/profiles", "/profiles/qa-prof", "/groups", "/groups/qa-group", "/identities", "/clusters",
    ];
    if (!owned.includes(path)) return route.fallback();
    expect(namesActor(request, role), `${request.url()} names ${role} and carries no bearer`).toBe(true);
    const method = request.method();
    const send = (body, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (method !== "GET") {
      let body;
      try { body = request.postDataJSON(); } catch { body = null; }
      const entry = { method, path, host: url.searchParams.get("host"), project: url.searchParams.get("project"), body };
      const declared = (method === "DELETE" && (path === "/networks/qa-net" || path === "/profiles/qa-prof")) ||
        (method === "PUT" && path === "/profiles/qa-prof") ||
        (["DELETE", "PATCH"].includes(method) && path === "/groups/qa-group");
      if (!declared || entry.host !== HOST) {
        state.refused.push(entry);
        return send({ detail: "Undeclared mutation" }, 405);
      }
      state.writes.push(entry);
      return send(writeBody, writeStatus);
    }
    state.reads.push({ path, at: Date.now() });
    if (path === "/nodes/names") return send([HOST]);
    if (path === "/projects/cluster-a") {
      return send({ host: HOST, projects: [{ name: "default", description: "", config: {} }], total: 1 });
    }
    if (path === "/networks") {
      return send({ total: 1, networks: [NETWORK], nodes: [HOST], unreachable_nodes: [], partial_nodes: [] });
    }
    if (path === "/networks/qa-net") return send(NETWORK);
    if (path === "/networks/qa-net/state") return send({ state: { state: "up", counters: {}, addresses: [] } });
    if (path === "/profiles") {
      return send({ total: 1, profiles: [PROFILE], nodes: [HOST], unreachable_nodes: [], partial_nodes: [] });
    }
    if (path === "/groups") {
      return send({ total: 1, groups: [GROUP], nodes: [HOST], unreachable_nodes: [], partial_nodes: [], unsupported_nodes: [] });
    }
    if (path === "/groups/qa-group") return send(GROUP);
    if (path === "/clusters") return send({ clusters: [], total: 0 });
    if (path === "/identities") return send({ total: 0, identities: [], nodes: [HOST], unreachable_nodes: [], partial_nodes: [] });
    if (path === "/profiles/qa-prof") return send({ ...PROFILE, etag: "qa-etag" });
  });
  return state;
}

function readsAfter(state, path, since) {
  return state.reads.filter((read) => read.path === path && read.at >= since).length;
}

async function expectClean(state) {
  expect(state.refused, "undeclared mutation").toEqual([]);
  await expectCleanHarness(state.base);
}

test("a network delete the cluster has not confirmed says it is still deleting", async ({ page }) => {
  await authenticate(page.context(), "partner");
  const api = await installWriteFixtures(page, "partner", {
    writeStatus: 504,
    writeBody: { detail: `${HOST} did not finish deleting network qa-net in time. It may still be applied; re-check the network list before retrying` },
  });
  await page.goto(`/inventory/networks/qa-net?host=${HOST}`);
  await page.getByRole("button", { name: "Delete network", exact: true }).click();
  const sent = Date.now();
  await page.getByRole("alertdialog").getByRole("button", { name: /Delete/ }).click();

  // The toast item itself: Radix also copies the text into a live region for the first second.
  const notice = page.getByRole("listitem").filter({ hasText: "Still deleting network" });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText(`"qa-net" is taking longer than usual on ${HOST}.`);
  await expect(page.getByText("Could not delete network", { exact: true })).toHaveCount(0);
  await expect(page).toHaveURL(/\/inventory\/networks$/);
  expect(api.writes).toHaveLength(1);
  await expect.poll(() => readsAfter(api, "/networks", sent)).toBeGreaterThan(0);
  await expectClean(api);
});

test("a refused network delete is still reported as a failure", async ({ page }) => {
  await authenticate(page.context(), "partner");
  const api = await installWriteFixtures(page, "partner", {
    writeStatus: 400,
    writeBody: { detail: "Network 'qa-net' is in use" },
  });
  await page.goto(`/inventory/networks/qa-net?host=${HOST}`);
  await page.getByRole("button", { name: "Delete network", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: /Delete/ }).click();

  await expect(page.getByText("Could not delete network", { exact: true })).toBeVisible();
  await expect(page.getByText("Network 'qa-net' is in use", { exact: true })).toBeVisible();
  await expect(page.getByText("Still deleting network", { exact: true })).toHaveCount(0);
  await expectClean(api);
});

test("a profile delete the proxy stopped waiting for says it is still deleting", async ({ page }) => {
  await authenticate(page.context(), "partner");
  const api = await installWriteFixtures(page, "partner", { writeStatus: 502, writeBody: { error: "Backend unavailable" } });
  await page.goto("/inventory/profiles");
  await page.getByRole("button", { name: "Actions for profile qa-prof", exact: true }).click();
  await page.getByRole("menuitem", { name: "Delete Profile", exact: true }).click();
  const sent = Date.now();
  await page.getByRole("button", { name: "Delete profile", exact: true }).click();

  await expect(page.getByText("Still deleting profile", { exact: true })).toBeVisible();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
  expect(api.writes).toHaveLength(1);
  await expect.poll(() => readsAfter(api, "/profiles", sent)).toBeGreaterThan(0);
  await expectClean(api);
});

test("a profile save the cluster has not confirmed keeps the edits and says so", async ({ page }) => {
  await authenticate(page.context(), "partner");
  const api = await installWriteFixtures(page, "partner", {
    writeStatus: 504,
    writeBody: { detail: `${HOST} did not finish the change in time. It may still be applying, so refresh the profile before retrying.` },
  });
  await page.goto("/inventory/profiles");
  await page.getByRole("button", { name: "Actions for profile qa-prof", exact: true }).click();
  await page.getByRole("menuitem", { name: "Edit Profile", exact: true }).click();
  const dialog = page.getByRole("dialog");
  const description = dialog.getByLabel("Description", { exact: true });
  await expect(description).toHaveValue("QA profile");
  await description.fill("QA profile, edited");
  await dialog.getByRole("button", { name: "Save Changes", exact: true }).click();

  await expect(dialog.getByText(`${HOST} has not confirmed the save yet, so it may still be applying.`, { exact: false })).toBeVisible();
  await expect(description).toHaveValue("QA profile, edited");
  expect(api.writes).toHaveLength(1);
  expect(api.writes[0].body.description).toBe("QA profile, edited");
  await expectClean(api);
});

for (const status of [504, 409]) {
  test(`a NIC address change answered ${status} ${status === 504 ? "says it is still changing" : "is reported as refused"}`, async ({ page }) => {
    await authenticate(page.context(), "partner");
    const api = await installApiFixtures(page, "partner", { snapshotInstancePage: true });
    const patches = [];
    await page.route(/\/api\/v1\/instances\/tenant-owned-vm\/devices\/eth0\/address(?:\?.*)?$/, async (route) => {
      const request = route.request();
      if (request.method() !== "PATCH") return route.fallback();
      expect(namesActor(request, "partner")).toBe(true);
      patches.push({ body: request.postDataJSON(), at: Date.now() });
      const detail = status === 504
        ? "cluster-a did not finish the change to eth0 in time. It may still be applied; refresh the instance before retrying"
        : "The address 10.0.0.250 is already reserved by another instance";
      return route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ detail }) });
    });
    await page.goto("/inventory/instances");
    await page.getByRole("button", { name: "tenant-owned-vm", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("tab", { name: "Devices", exact: true }).click();
    await dialog.getByRole("button", { name: "Reserve an address", exact: true }).click();
    await dialog.locator("#nic-addr-eth0").fill("10.0.0.250");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();

    await expect.poll(() => patches.length).toBe(1);
    expect(patches[0].body).toMatchObject({ host: "cluster-a", project: "tenant-a", ipv4_address: "10.0.0.250" });
    // A CSS locator: the open dialog hides everything outside it, the toast viewport included,
    // from the accessibility tree.
    const notice = page.locator("li").filter({ hasText: status === 504 ? "Still changing address" : "Could not change address" });
    await expect(notice).toBeVisible();
    if (status === 504) {
      await expect(notice).toContainText("cluster-a has not confirmed the change to eth0 yet.");
      await expect(page.getByText("Could not change address", { exact: true })).toHaveCount(0);
      await expect.poll(() => api.requests.filter(({ path, method, at }) =>
        method === "GET" && path.startsWith("/instances") && at >= patches[0].at).length).toBeGreaterThan(0);
    } else {
      await expect(notice).toContainText("already reserved by another instance");
      await expect(page.getByText("Still changing address", { exact: true })).toHaveCount(0);
    }
    await expectCleanHarness(api);
  });
}

async function openGroupAction(page, item) {
  await page.goto("/inventory/groups");
  await page.getByRole("button", { name: /actions for .*qa-group/i }).click();
  await page.getByRole("menuitem", { name: item }).click();
}

for (const { name, status, body, unknown } of [
  { name: "the cluster has not confirmed", status: 504, body: { detail: `${HOST} did not finish deleting the group in time` }, unknown: true },
  { name: "the proxy stopped waiting for", status: 502, body: { error: "Backend unavailable" }, unknown: true },
  { name: "the cluster itself failed", status: 502, body: { detail: "database is locked" }, unknown: false },
]) {
  test(`a group delete ${name} is reported as ${unknown ? "still running" : "a failure"}`, async ({ page }) => {
    await authenticate(page.context(), "partner");
    const api = await installWriteFixtures(page, "partner", { writeStatus: status, writeBody: body });
    await openGroupAction(page, /delete/i);
    await page.getByRole("alertdialog").getByRole("button", { name: /delete/i }).click();
    const [shown, absent] = unknown
      ? ["Still deleting group", "Could not delete group"]
      : ["Could not delete group", "Still deleting group"];
    await expect(page.getByText(shown, { exact: true })).toBeVisible();
    await expect(page.getByText(absent, { exact: true })).toHaveCount(0);
    expect(api.writes).toHaveLength(1);
    await expectClean(api);
  });
}

test("a permission the cluster refused is named after the save", async ({ page }) => {
  await authenticate(page.context(), "partner");
  const api = await installWriteFixtures(page, "partner", {
    writeStatus: 200,
    writeBody: { success: true, message: "saved", not_saved: [HIDDEN] },
  });
  await openGroupAction(page, /edit/i);
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("tab", { name: "Permissions" }).click();
  await dialog.getByRole("button", { name: /remove permission/i }).first().click();
  await dialog.getByRole("button", { name: "Save Permissions" }).click();
  // The open dialog hides the toast viewport from the accessibility tree.
  const notice = page.locator("li").filter({ hasText: "1 permission not saved" });
  await expect(notice).toContainText("can_view on instance hidden-vm");
  expect(api.writes).toHaveLength(1);
  await expectClean(api);
});
