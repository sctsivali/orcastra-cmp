const { test, expect } = require("@playwright/test");
const {
  authenticate, capture, expectCleanHarness, expectNoHorizontalOverflow, installApiFixtures,
} = require("../../support/fixtures.cjs");
const { OPERATOR_ORGANIZATIONS } = require("./routes.cjs");

// Operators > Organizations: who runs each organization, who is in it, and which clusters it has.

async function open(page, role = "admin", { mini = {}, write, ...options } = {}) {
  await authenticate(page.context(), role);
  const api = await installApiFixtures(page, role, { ...options, mini: { pages: true, ...mini } });
  const sent = [];
  await page.route(/\/api\/v1\/(organizations|operators\/op-[a-z]+\/organizations|operators\/organizations)(\/.*)?$/, async (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fallback();
    const entry = { method: request.method(), path: decodeURIComponent(new URL(request.url()).pathname.replace("/api/v1", "")), body: request.postDataJSON() };
    sent.push(entry);
    if (write) return write(route, entry);
    return route.fulfill({ status: entry.method === "DELETE" ? 204 : 200, ...(entry.method === "DELETE" ? {} : { json: {} }) });
  });
  await page.goto("/operators?section=organizations");
  await expect(page.getByRole("heading", { level: 1, name: "Operators" })).toBeVisible({ timeout: 20_000 });
  return { api, sent };
}

const rows = (page) => page.getByTestId("mini-organizations-table").locator("tbody tr[data-row-key]");
const members = (page, name = "Acme Hosting") => page.getByRole("list", { name: `Members of ${name}` });

async function expand(page, name = "Acme Hosting") {
  await page.getByRole("button", { name: `Show members of ${name}` }).click();
  await expect(members(page, name)).toBeVisible();
}

async function onOrganization(page, action, name = "Acme Hosting") {
  await page.getByRole("button", { name: `Actions for ${name}`, exact: true }).click();
  await page.getByRole("menuitem", { name: action, exact: true }).click();
}

async function onMember(page, email, action, name = "Acme Hosting") {
  await page.getByRole("button", { name: `Actions for ${email} in ${name}` }).click();
  await page.getByRole("menuitem", { name: action, exact: true }).click();
}

test("an Administrator finds an organization by a member and reads who runs it", async ({ page }, testInfo) => {
  const { api } = await open(page);
  await expect(rows(page)).toHaveCount(2);
  await page.getByPlaceholder("Search organizations or members").fill("tina");
  await expect(rows(page)).toHaveCount(1);
  await expand(page);
  const people = members(page).getByRole("listitem");
  await expect(people).toHaveCount(4);
  await expect(people.filter({ hasText: "Pat Partner" })).toContainText("Partner");
  await expect(people.filter({ hasText: "rex@e2e.invalid" })).toContainText("Revoked, cannot sign in");
  await expect(people.filter({ hasText: "robot@e2e.invalid" })).toContainText("No operator signs in with this address");
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "members");
  await expectCleanHarness(api);
});

const HELD = [{ operator_email: "tina@e2e.invalid", display_name: null, fingerprint: "a".repeat(64), not_after: null, current: false, manageable: true }];

for (const end of [true, false]) {
  test(`removing a Partner ${end ? "also ends" : "can leave"} the certificates they issued to its Tenants`, async ({ page }) => {
    const { sent } = await open(page, "admin", { mini: { issued: HELD } });
    const asked = page.waitForRequest((request) => request.method() === "DELETE");
    await expand(page);
    await onMember(page, "partner@e2e.invalid", "Remove");
    const dialog = page.getByRole("alertdialog");
    const choice = dialog.getByRole("checkbox", { name: "End the sign-in certificate they issued to somebody else" });
    await expect(choice).toBeChecked();
    if (!end) await choice.uncheck();
    await dialog.getByRole("button", { name: "Remove" }).click();
    await expect(dialog).toBeHidden();
    expect(sent.map(({ method, path }) => `${method} ${path}`)).toEqual(["DELETE /operators/organizations/7/members/partner@e2e.invalid"]);
    expect(new URL((await asked).url()).searchParams.get("end_issued_certificates")).toBe(String(end));
  });
}

test("what only an Administrator can end is said, and is not promised", async ({ page }) => {
  const { sent } = await open(page, "admin", { mini: { issued: [{ ...HELD[0], manageable: false }] } });
  await expand(page);
  await onMember(page, "partner@e2e.invalid", "Remove");
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("They also issued a certificate to tina@e2e.invalid, whom another organization manages. It stays active.");
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Remove" }).click();
  await expect(dialog).toBeHidden();
  expect(sent).toHaveLength(1);
  await expect(page.getByText(/needs? a new certificate/)).toHaveCount(0);
});

test("removing a Tenant asks nothing about certificates", async ({ page }) => {
  await open(page, "admin", { mini: { issued: HELD } });
  await expand(page);
  await onMember(page, "tina@e2e.invalid", "Remove");
  await expect(page.getByRole("alertdialog")).toContainText("leaves Acme Hosting");
  await expect(page.getByTestId("issued-certificates")).toHaveCount(0);
});

test("creating needs a name, sends one request on a double click, and shows a refusal in the dialog", async ({ page }) => {
  let refuse = true;
  const { sent } = await open(page, "partner", {
    write: (route, entry) => (refuse
      ? route.fulfill({ status: 409, json: { detail: "An organization with this name already exists" } })
      : route.fulfill({ status: 201, json: { id: 9, name: entry.body.name, slug: "north" } })),
  });
  await page.getByRole("button", { name: "Create Organization" }).click();
  const dialog = page.getByRole("dialog", { name: "Create Organization" });
  await dialog.getByRole("button", { name: "Create Organization" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Enter a name");
  await expect(dialog.getByLabel("Name", { exact: true })).toBeFocused();
  expect(sent).toEqual([]);

  await dialog.getByLabel("Name", { exact: true }).fill("  North Hosting  ");
  await dialog.getByRole("button", { name: "Create Organization" }).click();
  await expect(dialog).toContainText("An organization with this name already exists");
  await expect(dialog.getByLabel("Name", { exact: true })).toHaveValue("  North Hosting  ");

  refuse = false;
  await dialog.getByRole("button", { name: "Create Organization" }).dblclick();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("North Hosting created", { exact: true })).toBeVisible();
  expect(sent.map(({ body }) => body.name)).toEqual(["North Hosting", "North Hosting"]);
});

test("the first organization starts from the empty state", async ({ page }, testInfo) => {
  await open(page, "partner", { mini: { organizations: [] } });
  await expect(page.getByRole("heading", { name: "No organizations yet" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Create Organization" })).toHaveCount(1);
  await capture(page, testInfo, "empty");
});

test("an Administrator adds a Partner to run it, and a Tenant account only as a Tenant", async ({ page }, testInfo) => {
  const { sent } = await open(page);
  await onOrganization(page, "Add Member", "Borneo Labs");
  const dialog = page.getByRole("dialog", { name: "Add Member" });
  await expect(dialog.getByRole("button", { name: "Add Member" })).toBeDisabled();
  await dialog.getByLabel("Operator").click();
  await page.getByRole("option", { name: /tina@e2e.invalid/ }).click();
  await expect(dialog.getByLabel("Role in This Organization")).toBeDisabled();
  await expect(dialog.getByLabel("Role in This Organization")).toContainText("Tenant");
  await dialog.getByLabel("Operator").click();
  await page.getByRole("option", { name: /Pat Partner/ }).click();
  await expect(dialog.getByLabel("Role in This Organization")).toBeEnabled();
  await expect(dialog.getByLabel("Role in This Organization")).toContainText("Partner");
  await capture(page, testInfo, "add-member");
  await dialog.getByRole("button", { name: "Add Member" }).dblclick();
  await expect(dialog).toBeHidden();
  expect(sent).toEqual([{ method: "PUT", path: "/operators/op-partner/organizations/8", body: { role: "partner" } }]);
});

test("a Tenant from another organization is added with a word about its certificate", async ({ page }) => {
  await open(page, "admin", {
    write: (route) => route.fulfill({
      status: 200, json: { user_email: "tina@e2e.invalid", organization_id: 8, role: "tenant", certificates_ended: 1 },
    }),
  });
  await onOrganization(page, "Add Member", "Borneo Labs");
  const dialog = page.getByRole("dialog", { name: "Add Member" });
  const note = dialog.getByText("A certificate issued by a Partner who does not run Borneo Labs ends");
  await dialog.getByLabel("Operator").click();
  await page.getByRole("option", { name: /Pat Partner/ }).click();
  await expect(note).toHaveCount(0);
  await dialog.getByLabel("Operator").click();
  await page.getByRole("option", { name: /tina@e2e.invalid/ }).click();
  await expect(note).toBeVisible();
  await dialog.getByRole("button", { name: "Add Member" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("They cannot sign in with a certificate that ended.").first()).toBeVisible();
});

test("a Partner is told nothing about an operator it may not read", async ({ page }) => {
  const hidden = { operator_uuid: null, operator_role: null, operator_status: null, operator_hidden: true, removable: false };
  await open(page, "partner", {
    mini: { organizations: [{ ...OPERATOR_ORGANIZATIONS[0], members: OPERATOR_ORGANIZATIONS[0].members.map((m) => (
      m.user_email === "rex@e2e.invalid" ? { ...m, ...hidden } : m)) }] },
  });
  await expand(page);
  const people = members(page).getByRole("listitem");
  const row = people.filter({ hasText: "rex@e2e.invalid" });
  await expect(row).toContainText("Tenant");
  await expect(row).not.toContainText("cannot sign in");
  await expect(row).not.toContainText("No operator signs in");
  await expect(people.filter({ hasText: "robot@e2e.invalid" })).toContainText("No operator signs in with this address");
  await expect(page.getByRole("button", { name: "Actions for rex@e2e.invalid in Acme Hosting" })).toHaveCount(0);
});

test("somebody already in the organization is not offered again", async ({ page }) => {
  await open(page);
  await onOrganization(page, "Add Member");
  const dialog = page.getByRole("dialog", { name: "Add Member" });
  await expect(dialog.getByLabel("Operator")).toBeDisabled();
  await expect(dialog.getByLabel("Operator")).toContainText("No operator to add");
  await expect(dialog).toContainText("Somebody new needs a certificate first, under Operators.");
});

test("a Partner adds only its Tenants and is offered no role", async ({ page }) => {
  await open(page, "partner", {
    mini: { organizations: [{ ...OPERATOR_ORGANIZATIONS[0], members: OPERATOR_ORGANIZATIONS[0].members.filter((m) => m.role === "partner").map((m) => ({ ...m, removable: false })) }] },
  });
  await onOrganization(page, "Add Member");
  const dialog = page.getByRole("dialog", { name: "Add Member" });
  await expect(dialog.getByLabel("Role in This Organization")).toHaveCount(0);
  await dialog.getByLabel("Operator").click();
  await expect(page.getByRole("option", { name: /tina@e2e.invalid/ })).toBeVisible();
  await expect(page.getByRole("option", { name: /partner@e2e.invalid/ })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("option")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expand(page);
  await expect(page.getByRole("button", { name: "Actions for partner@e2e.invalid in Acme Hosting" })).toHaveCount(0);
});

test("removing says what ends, and a refusal stays in the dialog", async ({ page }) => {
  let refuse = true;
  const { sent } = await open(page, "admin", {
    write: (route) => (refuse
      ? route.fulfill({ status: 503, json: { detail: "The key store did not answer. Nothing was changed." } })
      : route.fulfill({ status: 204 })),
  });
  await expand(page);
  await onMember(page, "tina@e2e.invalid", "Remove");
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("The API keys and cluster certificates they made for clusters they lose stop working.");
  await dialog.getByRole("button", { name: "Remove" }).click();
  await expect(dialog).toContainText("The key store did not answer. Nothing was changed.");
  refuse = false;
  await dialog.getByRole("button", { name: "Remove" }).dblclick();
  await expect(dialog).toBeHidden();
  expect(sent).toHaveLength(2);
  expect(sent[1]).toEqual({ method: "DELETE", path: "/organizations/7/members/tina@e2e.invalid", body: null });
});

test("a Tenant account cannot be made to run an organization, a Partner can stop running one", async ({ page }) => {
  const { sent } = await open(page);
  await expand(page);
  await page.getByRole("button", { name: "Actions for tina@e2e.invalid in Acme Hosting" }).click();
  await expect(page.getByRole("menuitem", { name: /Make Partner/ })).toHaveAttribute("aria-disabled", "true");
  await expect(page.getByRole("menuitem", { name: /Make Partner/ })).toContainText("Make them a Partner under Operators first.");
  await page.keyboard.press("Escape");
  await onMember(page, "partner@e2e.invalid", "Make Tenant");
  await page.getByRole("alertdialog").getByRole("button", { name: "Make Tenant" }).click();
  await expect(page.getByRole("alertdialog")).toBeHidden();
  expect(sent).toEqual([{ method: "PUT", path: "/operators/op-partner/organizations/7", body: { role: "tenant" } }]);
});

test("the creator cannot be removed, and the menu says what to do instead", async ({ page }) => {
  await open(page);
  await expand(page, "Borneo Labs");
  await page.getByRole("button", { name: "Actions for admin@e2e.invalid in Borneo Labs" }).click();
  const remove = page.getByRole("menuitem", { name: /Remove/ });
  await expect(remove).toHaveAttribute("aria-disabled", "true");
  await expect(remove).toContainText("Revoke the operator to take that away.");
});

test("a Tenant's access opens on the policies of the organizations that manage it", async ({ page }, testInfo) => {
  const { api } = await open(page);
  await expand(page);
  await onMember(page, "tina@e2e.invalid", "Access");
  await expect(page.getByRole("dialog")).toContainText("tina@e2e.invalid");
  await capture(page, testInfo, "tenant-access");
  expect(api.requests.some(({ path }) => path.startsWith("/integrations"))).toBe(false);
});

test("an organization's clusters are listed and can be added from what the caller may bind", async ({ page }, testInfo) => {
  await open(page);
  await page.route(/\/api\/v1\/organizations\/7\/cluster-candidates$/, (route) => route.fulfill({ json: ["cluster-b"] }));
  await onOrganization(page, "Clusters");
  const dialog = page.getByRole("dialog", { name: "Clusters" });
  await expect(dialog.getByRole("list", { name: "Clusters bound to acme-hosting" })).toContainText("cluster-a");
  await dialog.getByLabel("Add Cluster").click();
  await expect(page.getByRole("option", { name: "cluster-b" })).toBeVisible();
  await capture(page, testInfo, "clusters");
});

test("read-only mode leaves the lists and takes every change away", async ({ page }) => {
  const { api } = await open(page, "admin", { readOnly: true });
  await expect(page.getByRole("button", { name: "Create Organization" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Actions for Acme Hosting", exact: true })).toHaveCount(0);
  await expand(page);
  await page.getByRole("button", { name: "Actions for tina@e2e.invalid in Acme Hosting" }).click();
  await expect(page.getByRole("menuitem")).toHaveCount(1);
  await expect(page.getByRole("menuitem", { name: "Access" })).toBeVisible();
  await expectCleanHarness(api);
});

test("a list that cannot be read offers a retry instead of an empty page", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin", { mini: { pages: true } });
  let down = true;
  await page.route(/\/api\/v1\/operators\/organizations$/, (route) => (down ? route.fulfill({ status: 503, json: { detail: "down" } }) : route.fallback()));
  await page.goto("/operators?section=organizations");
  const retry = page.getByRole("button", { name: /Retry|Try Again/i }).first();
  await expect(retry).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("No organizations yet")).toHaveCount(0);
  down = false;
  await retry.click();
  await expect(rows(page)).toHaveCount(2);
});
