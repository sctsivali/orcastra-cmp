const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow, installApiFixtures } = require("../../support/fixtures.cjs");

// Taking a role or a sign-in away ends what the operator made. The dialog says so before the click,
// and the page says so afterwards when a key could not be ended yet.

const ending = (user_email, fields) => ({
  user_email, organization_id: 7, organization_name: "Acme Hosting", state: "waiting", reason: null, clusters: ["lab"],
  keys: [], requested_at: "2026-12-26T09:30:00Z", ...fields,
});

async function openOperators(page, { role = "admin", mini = {}, write } = {}) {
  await authenticate(page.context(), role);
  await installApiFixtures(page, role, { mini: { pages: true, ...mini } });
  const sent = [];
  await page.route(/\/api\/v1\/operators\/op-[a-z]+$/, async (route) => {
    const request = route.request();
    sent.push({ method: request.method(), path: new URL(request.url()).pathname, body: request.postDataJSON() });
    return write ? write(route) : route.fulfill({ json: {} });
  });
  await page.goto("/operators");
  await expect(page.getByTestId("mini-operators-table")).toBeVisible({ timeout: 20_000 });
  return sent;
}

async function choose(page, email, action) {
  await page.getByRole("button", { name: `Actions for ${email}` }).click();
  await page.getByRole("menuitem", { name: action, exact: true }).click();
  return page.getByRole("alertdialog");
}

const ENDS = "The API keys and cluster certificates they made end, with their View Only access and open access requests. Add-ons they both published and installed stop.";

test("revoking says what ends with the access, and sends one change", async ({ page }, testInfo) => {
  const sent = await openOperators(page);
  const dialog = await choose(page, "partner@e2e.invalid", "Revoke");
  await expect(dialog).toContainText(ENDS);
  await expect(dialog).toContainText("Reactivating later brings none of it back.");
  await capture(page, testInfo, "revoke");
  await dialog.getByRole("button", { name: "Revoke" }).dblclick();
  await expect(dialog).toBeHidden();
  expect(sent).toEqual([{ method: "PATCH", path: "/api/v1/operators/op-partner", body: { status: "revoked" } }]);
});

test("a lower role says which keys end, and giving it back does not bring them back", async ({ page }) => {
  const sent = await openOperators(page);
  const dialog = await choose(page, "partner@e2e.invalid", "Make Tenant");
  await expect(dialog).toContainText(ENDS);
  await expect(dialog).toContainText("Giving the role back does not bring them back.");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(sent).toEqual([]);
});

test("a higher role warns about reach and says nothing about keys ending", async ({ page }) => {
  await openOperators(page);
  const dialog = await choose(page, "tina@e2e.invalid", "Make Partner");
  await expect(dialog).not.toContainText("API keys");
});

test("deleting and reactivating are honest about what comes back", async ({ page }) => {
  await openOperators(page);
  let dialog = await choose(page, "tina@e2e.invalid", "Delete");
  await expect(dialog).toContainText("restoring brings the operator back without the keys");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  dialog = await choose(page, "rex@e2e.invalid", "Reactivate");
  await expect(dialog).toContainText("API keys and cluster certificates that ended stay ended.");
});

// ── certificates they issued to others ────────────────────────────────────────────────────────

const issued = (operator_email, fields) => ({
  operator_email, display_name: null, fingerprint: `${operator_email.length}`.repeat(32), not_after: "2027-12-26T09:30:00Z", current: false, manageable: true, ...fields,
});
const ISSUED = [issued("tina@e2e.invalid"), issued("tina@e2e.invalid", { fingerprint: "b".repeat(64) }), issued("rex@e2e.invalid")];

test("revoking names whose certificate they issued, and ends those with it", async ({ page }, testInfo) => {
  const sent = await openOperators(page, { mini: { issued: ISSUED } });
  const dialog = await choose(page, "partner@e2e.invalid", "Revoke");
  await expect(dialog.getByRole("checkbox", { name: "End the 3 sign-in certificates they issued to others" })).toBeChecked();
  await expect(dialog.getByRole("list", { name: "Operators whose certificate they issued" }).getByRole("listitem"))
    .toHaveText(["tina@e2e.invalid (2 certificates)", "rex@e2e.invalid"]);
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "revoke-issued");
  await dialog.getByRole("button", { name: "Revoke" }).dblclick();
  await expect(dialog).toBeHidden();
  expect(sent).toEqual([{ method: "PATCH", path: "/api/v1/operators/op-partner", body: { status: "revoked", end_issued_certificates: true } }]);
  await expect(page.getByText("2 operators need a new certificate. Issue them under Operators.").first()).toBeVisible();
});

test("they can be left active, and the next person starts from the safe choice again", async ({ page }) => {
  const sent = await openOperators(page, { mini: { issued: ISSUED } });
  let dialog = await choose(page, "partner@e2e.invalid", "Make Tenant");
  await dialog.getByRole("checkbox").uncheck();
  await dialog.getByRole("button", { name: "Change Role" }).click();
  await expect(dialog).toBeHidden();
  expect(sent.map(({ body }) => body)).toEqual([{ role: "tenant" }]);
  await expect(page.getByText(/need a new certificate/)).toHaveCount(0);
  dialog = await choose(page, "tina@e2e.invalid", "Delete");
  await expect(dialog.getByRole("checkbox")).toBeChecked();
});

test("the certificate the Administrator signed in with is explained and not counted", async ({ page }) => {
  const sent = await openOperators(page, { mini: { issued: [issued("admin@e2e.invalid", { current: true })] } });
  const dialog = await choose(page, "partner@e2e.invalid", "Revoke");
  await expect(dialog).toContainText("They also issued the certificate you are signed in with. It stays active");
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Revoke" }).click();
  await expect(dialog).toBeHidden();
  expect(sent.map(({ body }) => body)).toEqual([{ status: "revoked" }]);
});

test("a list that cannot be read does not hold up a revoke, and they still end", async ({ page }) => {
  const sent = await openOperators(page);
  await page.route(/\/api\/v1\/operators\/issued-certificates/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  const dialog = await choose(page, "partner@e2e.invalid", "Revoke");
  await expect(dialog).toContainText("The list could not be read.", { timeout: 15_000 });
  await dialog.getByRole("button", { name: "Revoke" }).click();
  await expect(dialog).toBeHidden();
  expect(sent.map(({ body }) => body)).toEqual([{ status: "revoked", end_issued_certificates: true }]);
});

test("nothing is asked where nobody loses access", async ({ page }) => {
  await openOperators(page, { mini: { issued: ISSUED } });
  for (const [email, action] of [["tina@e2e.invalid", "Make Partner"], ["rex@e2e.invalid", "Reactivate"]]) {
    const dialog = await choose(page, email, action);
    await expect(dialog.getByTestId("issued-certificates")).toHaveCount(0);
    await dialog.getByRole("button", { name: "Cancel" }).click();
  }
});

test("a refused revoke is not reported as done", async ({ page }) => {
  await openOperators(page, {
    write: (route) => route.fulfill({ status: 409, json: { detail: "The last active Administrator cannot be revoked" } }),
  });
  const dialog = await choose(page, "partner@e2e.invalid", "Revoke");
  await dialog.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByText("The last active Administrator cannot be revoked").first()).toBeVisible();
  await expect(page.getByText(/^partner@e2e.invalid (is|was)? ?revoked/)).toHaveCount(0);
});

for (const role of ["admin", "partner"]) {
  test(`${role} sees which keys of revoked operators still work, and why`, async ({ page }, testInfo) => {
    await openOperators(page, {
      role,
      mini: {
        endedAccess: [
          ending("citra@e2e.invalid", { reason: "cluster_unreachable" }),
          ending("dewi@e2e.invalid", { reason: "cluster_unregistered", clusters: ["old-lab"] }),
          ending("fajar@e2e.invalid", {}),
        ],
      },
    });
    const notice = page.getByTestId("ended-access-waiting");
    await expect(notice).toContainText("Keys of 2 people who lost access may still work");
    await expect(notice).toContainText("lab did not answer");
    await expect(notice).toContainText("old-lab is no longer registered here. Remove the certificate on that server");
    await expect(notice).not.toContainText("fajar@e2e.invalid");
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, `${role}-keys-still-working`);
  });
}

test("a list that cannot be read is not taken for an empty one", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin", { mini: { pages: true } });
  await page.route(/\/api\/v1\/operators\/ended-access$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.goto("/operators");
  await expect(page.getByText("Could not read whether the keys of people who lost access have ended.")).toBeVisible({ timeout: 20_000 });
});
