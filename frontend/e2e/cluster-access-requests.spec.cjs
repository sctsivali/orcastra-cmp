const { test, expect } = require("@playwright/test");
const { authenticate, capture, expectNoHorizontalOverflow, installApiFixtures } = require("./support/fixtures.cjs");
const { ACCESS_REQUESTS_HREF } = require("./support/edition.cjs");
const { installSettingsFixtures, expectCleanSettingsHarness } = require("./support/settings-fixtures.cjs");

// Registering a cluster someone else registered used to end in a toast. Now the page offers a
// request, follows it, and whoever runs the cluster answers it with View Only or Full Access.

const HOUR = 3600e3;
const at = (offset) => new Date(Date.now() + offset).toISOString();
const CLUSTER = "jkt-edge-01";

const mine = (overrides = {}) => ({
  id: "11111111-1111-4111-8111-111111111111", cluster_id: CLUSTER, asked_as: null, state: "pending", level: null,
  match_code: "K7 42", organization_name: null, next_step: null,
  created_at: at(-60e3), expires_at: at(14 * 24 * HOUR), can_ask_again_at: null, ...overrides,
});

const ACME = { id: 3, name: "Acme", synced: false, full_access_blocked: null };
const SYNCED = { id: 4, name: "Nusantara Cloud", synced: true, full_access_blocked: null };
const asked = (overrides = {}) => ({
  id: "22222222-2222-4222-8222-222222222222", cluster_id: CLUSTER, requester_email: "bob@example.com",
  match_code: "K7 42", state: "pending", level: null, created_at: at(-5 * 60e3), expires_at: at(14 * 24 * HOUR),
  organizations: [ACME], has_view_only: false, reason: null, outcome: null, roster_push: null,
  invitation_expires_at: null, slow: false, can_retry: false, ...overrides,
});
const viewer = (overrides = {}) => ({
  id: 9, cluster_id: CLUSTER, user_email: "carol@example.com", granted_by: "alice@example.com",
  created_at: at(-24 * HOUR), organization: ACME, request_id: "33333333-3333-4333-8333-333333333333", ...overrides,
});

const OWNED = {
  error: "cluster_owned_by_another",
  message: "This cluster is already owned by another organization.",
};

/** The register page, with a server that refuses the cluster and keeps the request. */
async function openRegister(page, {
  refusal = OWNED, status = 403, access = { requests: [], view_only_clusters: [] }, answer, request = mine(), role = "partner",
} = {}) {
  await authenticate(page.context(), role);
  await installApiFixtures(page, role);
  const state = { access, asks: [], registrations: 0, sent: [] };
  await page.route(/\/api\/v1\/clusters\/certificate-lifetimes$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.route(/\/api\/v1\/clusters\/register$/, (route) => {
    state.registrations += 1;
    state.sent.push(route.request().postDataJSON());
    if (state.accepts) return route.fulfill({ status: 201, json: state.accepts });
    return route.fulfill({ status, json: { detail: refusal } });
  });
  await page.route(/\/api\/v1\/cluster-access\/mine$/, (route) => route.fulfill({ json: state.access }));
  await page.route(/\/api\/v1\/cluster-access\/requests$/, async (route) => {
    state.asks.push(route.request().postDataJSON());
    if (answer) return route.fulfill(answer);
    state.access = { ...state.access, requests: [request] };
    return route.fulfill({ status: 201, json: request });
  });
  await page.goto("/register-node");
  return state;
}

async function register(page) {
  await page.getByLabel("Cluster ID").fill(CLUSTER);
  await page.getByLabel("Display Name").fill("Jakarta Edge");
  await page.getByLabel("Endpoint").fill("https://203.0.113.40:8443");
  await page.getByRole("combobox", { name: /Region/ }).click();
  await page.getByPlaceholder(/Search/).fill("Aceh Selatan");
  await page.getByRole("option", { name: /Aceh Selatan/ }).first().click();
  await page.getByRole("button", { name: /Register/ }).click();
}

test("a refused registration offers a request, sends it once and shows the code", async ({ page }, testInfo) => {
  const state = await openRegister(page);
  await register(page);

  const offer = page.getByTestId("cluster-access-already-registered");
  await expect(offer.getByRole("heading", { name: "This Cluster Is Already Registered" })).toBeFocused();
  await expect(offer).toContainText(CLUSTER);
  await expect(page.getByText("already owned by another organization")).toHaveCount(0);
  await expect(page.getByLabel("Display Name")).toHaveValue("Jakarta Edge");
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "refused");

  await offer.getByRole("button", { name: "Request Access" }).dblclick();
  const sent = page.getByTestId("cluster-access-pending");
  await expect(sent.getByRole("heading", { name: "Request Sent" })).toBeFocused();
  await expect(sent).toContainText("K7 42");
  await expect(offer).toHaveCount(0);
  expect(state.asks).toEqual([{ cluster_id: CLUSTER }]);
  await capture(page, testInfo, "pending");

  // Registering again while the request is open shows the same request, not a second offer.
  await page.getByRole("button", { name: /Register/ }).click();
  await expect.poll(() => state.registrations).toBe(2);
  await expect(sent).toHaveCount(1);
  await expect(offer).toHaveCount(0);
});

test("a member with a lower role is told whom to ask", async ({ page }) => {
  const message = "You are already a member of Acme, but your role there cannot register clusters. Ask someone who runs Acme to change your role.";
  await openRegister(page, {
    refusal: "Not permitted on a cluster shared with another organization",
    answer: { status: 409, json: { detail: { error: "already_member", message } } },
  });
  await register(page);
  await page.getByRole("button", { name: "Request Access" }).click();
  const refused = page.getByTestId("cluster-access-refused");
  await expect(refused.getByRole("heading", { name: "Your Role Cannot Register This Cluster" })).toBeFocused();
  await expect(refused).toContainText(message);
  await expect(refused.getByRole("button")).toHaveCount(0);
});

test("a request that could not be sent can be sent again", async ({ page }) => {
  const state = await openRegister(page, { answer: { status: 500, json: { detail: "Internal error" } } });
  await register(page);
  await page.getByRole("button", { name: "Request Access" }).click();
  const refused = page.getByTestId("cluster-access-refused");
  await expect(refused.getByRole("heading", { name: "Could Not Send the Request" })).toBeVisible();
  await refused.getByRole("button", { name: "Try Again" }).click();
  await expect.poll(() => state.asks.length).toBe(2);
  // The failure stays in place while it is sent again: the first offer does not come back.
  await expect(refused.getByRole("heading", { name: "Could Not Send the Request" })).toBeFocused();
  await expect(page.getByTestId("cluster-access-already-registered")).toHaveCount(0);
});

test("a request that was sent shows even when the list cannot be read", async ({ page }) => {
  await openRegister(page);
  await page.unroute(/\/api\/v1\/cluster-access\/mine$/);
  await page.route(/\/api\/v1\/cluster-access\/mine$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await register(page);
  await page.getByRole("button", { name: "Request Access" }).click();
  await expect(page.getByTestId("cluster-access-pending")).toContainText("K7 42");
  await expect(page.getByTestId("cluster-access-already-registered")).toHaveCount(0);
});

test("a closed request is asked again from the message itself", async ({ page }) => {
  const state = await openRegister(page, {
    access: { requests: [mine({ state: "expired", match_code: null })], view_only_clusters: [] },
  });
  await page.getByRole("button", { name: `Ask Again for ${CLUSTER}` }).dblclick();
  await expect(page.getByTestId("cluster-access-pending")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Request Closed" })).toHaveCount(0);
  expect(state.asks).toEqual([{ cluster_id: CLUSTER }]);
});

test("putting a message away keeps the keyboard where it was", async ({ page }) => {
  await openRegister(page, { access: { requests: [mine({ state: "expired" })], view_only_clusters: [] } });
  await page.getByRole("button", { name: "Dismiss: Request Closed" }).press("Enter");
  await expect(page.getByRole("heading", { name: "Request Closed" })).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);
});

test("an answer that arrives while typing does not take the keyboard away", async ({ page }) => {
  await page.clock.install();
  const state = await openRegister(page);
  await register(page);
  await page.getByRole("button", { name: "Request Access" }).click();
  await expect(page.getByTestId("cluster-access-pending")).toBeVisible();
  const name = page.getByLabel("Display Name");
  await name.focus();
  state.access = { requests: [mine({ state: "approved", level: "view", match_code: null })], view_only_clusters: [CLUSTER] };
  await page.clock.fastForward(20_000);
  await expect(page.getByRole("heading", { name: "You Can View This Cluster" })).toBeVisible();
  await expect(name).toBeFocused();
  await expect(page.getByRole("status").filter({ hasText: `${CLUSTER}: You Can View This Cluster` })).toHaveCount(1);
});

test("any other refusal keeps its own message", async ({ page }) => {
  await openRegister(page, { refusal: "Read-only mode is on" });
  await register(page);
  await expect(page.getByText("Read-only mode is on").first()).toBeVisible();
  // Beside the button too, because the toast is gone in seconds.
  await expect(page.getByTestId("register-error")).toHaveText("Read-only mode is on");
  await expect(page.getByTestId("cluster-access-already-registered")).toHaveCount(0);
});

const FOLLOWED = [
  ["waiting", { state: "waiting", level: "full" }, "Approved, Waiting for OrcaHub"],
  ["invited", { state: "waiting", level: "full", next_step: "accept_invitation" }, "Accept Your OrcaHub Invitation"],
  ["no-account", { state: "failed", level: "full", next_step: "create_account" }, "You Need an OrcaHub Account"],
  ["failed", { state: "failed", level: "full" }, "Approved, but Not Finished"],
  ["approved-view", { state: "approved", level: "view" }, "You Can View This Cluster"],
  ["approved-full", { state: "approved", level: "full", organization_name: "Acme" }, "You Have Full Access"],
  ["declined", { state: "declined", can_ask_again_at: at(20 * HOUR) }, "Request Declined"],
  ["expired", { state: "expired" }, "Request Closed"],
];

for (const [name, request, title] of FOLLOWED) {
  test(`the requester reads where it stands: ${name}`, async ({ page }, testInfo) => {
    await openRegister(page, { access: { requests: [mine(request)], view_only_clusters: [] } });
    const heading = page.getByRole("heading", { name: title });
    await expect(heading).toBeVisible();
    // Only a settled request can be put away, and it stays away after a reload.
    const dismiss = page.getByRole("button", { name: `Dismiss: ${title}` });
    const settled = ["approved", "declined", "expired"].includes(request.state);
    await expect(dismiss).toHaveCount(settled ? 1 : 0);
    if (request.state === "approved") {
      await expect(page.getByRole("link", { name: `Open Cluster ${CLUSTER}` })).toHaveAttribute("href", new RegExp(CLUSTER));
    }
    await expectNoHorizontalOverflow(page);
    await capture(page, testInfo, name);
    if (settled) {
      await dismiss.click();
      await expect(heading).toHaveCount(0);
      await page.reload();
      await expect(page.getByRole("heading", { name: "Register Cluster" }).first()).toBeVisible();
      await expect(heading).toHaveCount(0);
    }
  });
}

for (const [level, extra, title] of [
  ["view", {}, "You Can View This Cluster"],
  ["full", { organization_name: "Acme" }, "You Have Full Access"],
]) {
  test(`the answer replaces the refusal on the page that asked: ${level}`, async ({ page }) => {
    await page.clock.install();
    const state = await openRegister(page);
    await register(page);
    const offer = page.getByTestId("cluster-access-already-registered");
    await offer.getByRole("button", { name: "Request Access" }).click();
    await expect(page.getByTestId("cluster-access-pending")).toBeVisible();

    state.access = {
      requests: [mine({ state: "approved", level, match_code: null, ...extra })],
      view_only_clusters: level === "view" ? [CLUSTER] : [],
    };
    await page.clock.fastForward(20_000);
    const answer = page.getByTestId("cluster-access-approved");
    await expect(answer.getByRole("heading", { name: title })).toBeVisible();
    await expect(answer.getByRole("link", { name: `Open Cluster ${CLUSTER}` })).toBeVisible();
    await expect(offer).toHaveCount(0);

    if (level === "view") {
      // Registering it once more is a new refusal, so the way to ask for more is offered again.
      await page.getByRole("button", { name: /Register/ }).click();
      await expect(offer.getByRole("button", { name: "Request More Access" })).toBeVisible();
    }
  });
}

// The server itself is registered, under an id the person who typed another one is not told.

const ENDPOINT = "https://203.0.113.40:8443";
const HIDDEN_NAME = "prod-main";
const sameServer = (extra = {}) => ({
  error: "server_already_registered",
  message: "This server is already registered under another Cluster ID. Ask the people who run it for access.",
  ...extra,
});

test("a registered server under another id is asked for by the id typed here", async ({ page }, testInfo) => {
  await page.clock.install();
  const state = await openRegister(page, {
    refusal: sameServer(), status: 409, request: mine({ asked_as: CLUSTER }),
  });
  await register(page);
  const offer = page.getByTestId("cluster-access-already-registered");
  await expect(offer.getByRole("heading", { name: "This Server Is Already Registered" })).toBeFocused();
  await expect(offer).toContainText("under a different Cluster ID");
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "same-server");

  await offer.getByRole("button", { name: "Request Access" }).dblclick();
  const sent = page.getByTestId("cluster-access-pending");
  await expect(sent.getByRole("heading", { name: "Request Sent" })).toBeFocused();
  await expect(sent).toContainText(`the server you tried to register as ${CLUSTER}`);
  await expect(offer).toHaveCount(0);
  expect(state.asks).toEqual([{ cluster_id: CLUSTER, endpoint: ENDPOINT }]);
  await capture(page, testInfo, "same-server-pending");

  // Approved: the cluster's own name appears, tied to the one they typed.
  state.access = {
    requests: [mine({ cluster_id: HIDDEN_NAME, asked_as: CLUSTER, state: "approved", level: "view", match_code: null })],
    view_only_clusters: [HIDDEN_NAME],
  };
  await page.clock.fastForward(20_000);
  const answer = page.getByTestId("cluster-access-approved");
  await expect(answer.getByRole("heading", { name: "You Can View This Cluster" })).toBeVisible();
  await expect(answer).toContainText(`This is the server you tried to register as ${CLUSTER}.`);
  await expect(answer.getByRole("link", { name: `Open Cluster ${HIDDEN_NAME}` })).toHaveAttribute("href", new RegExp(HIDDEN_NAME));
  await expect(offer).toHaveCount(0);
  await capture(page, testInfo, "same-server-approved");
});

test("a request for another cluster is not taken for this server's", async ({ page }) => {
  await openRegister(page, {
    refusal: sameServer(), status: 409, access: { requests: [mine()], view_only_clusters: [] },
  });
  await register(page);
  await expect(page.getByTestId("cluster-access-already-registered").getByRole("button", { name: "Request Access" })).toBeVisible();
  await expect(page.getByTestId("cluster-access-pending")).toHaveCount(1);
});

test("a server the person already has opens instead of asking", async ({ page }, testInfo) => {
  await openRegister(page, { refusal: sameServer({ cluster_id: HIDDEN_NAME, view_only: false }), status: 409 });
  await register(page);
  const held = page.getByTestId("cluster-access-held");
  await expect(held.getByRole("heading", { name: "You Already Have This Server" })).toBeFocused();
  await expect(held.getByRole("link", { name: `Open Cluster ${HIDDEN_NAME}` })).toHaveAttribute("href", new RegExp(HIDDEN_NAME));
  await expect(held.getByRole("button")).toHaveCount(0);
  await capture(page, testInfo, "same-server-held");
});

test("a server someone only claimed offers no way to them", async ({ page }, testInfo) => {
  const state = await openRegister(page, { refusal: sameServer({ unconfirmed: true }), status: 409 });
  await register(page);
  const claimed = page.getByTestId("cluster-access-unconfirmed");
  await expect(claimed.getByRole("heading", { name: "This Server Is Already Registered" })).toBeFocused();
  await expect(claimed).toContainText("ask an Administrator to remove it");
  await expect(page.getByRole("button", { name: /Request/ })).toHaveCount(0);
  expect(state.asks).toEqual([]);
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "same-server-unconfirmed");
});

test("a server the person may only view offers more access to that cluster", async ({ page }) => {
  const state = await openRegister(page, {
    refusal: sameServer({ cluster_id: HIDDEN_NAME, view_only: true }), status: 409,
    access: { requests: [], view_only_clusters: [HIDDEN_NAME] },
  });
  await register(page);
  const offer = page.getByTestId("cluster-access-already-registered");
  await expect(offer.getByRole("heading", { name: "You Can Already View This Cluster" })).toBeFocused();
  await offer.getByRole("button", { name: "Request More Access" }).click();
  await expect.poll(() => state.asks).toEqual([{ cluster_id: HIDDEN_NAME }]);
});

test("an Administrator reads why, and registers a different server anyway", async ({ page }, testInfo) => {
  const state = await openRegister(page, {
    role: "admin", status: 409,
    refusal: sameServer({ same_as: [
      { cluster_id: HIDDEN_NAME, by: "certificate", trusted: true },
      { cluster_id: "claimed-only", by: "address", trusted: false },
    ] }),
  });
  await register(page);
  const warning = page.getByTestId("cluster-access-same-server");
  await expect(warning.getByRole("heading", { name: "This Server Looks Already Registered" })).toBeFocused();
  await expect(warning.getByText(`It presents the same certificate as ${HIDDEN_NAME}.`)).not.toContainText("never trusted");
  await expect(warning).toContainText(`You are registering ${ENDPOINT} as ${CLUSTER}.`);
  await expect(warning).toContainText("It has the same address as claimed-only. The server never trusted that registration");
  await expect(warning.getByRole("link", { name: `Open Cluster ${HIDDEN_NAME}` })).toBeVisible();
  await expect(warning.getByRole("button", { name: "Request Access" })).toHaveCount(0);
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "same-server-admin");

  // What was refused is what gets confirmed, whatever the form says by now.
  await page.getByLabel("Endpoint").fill("https://203.0.113.41:8443");
  state.accepts = {
    success: true, message: "ok", cluster_id: CLUSTER, status: "not_authorized", certificate_generated: true,
    trust_added: false, certificate: "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----", cluster_type: null,
  };
  await warning.getByRole("button", { name: "Register Anyway" }).dblclick();
  await expect(page.getByText("Certificate Generated Successfully", { exact: true })).toBeVisible();
  await expect(warning).toHaveCount(0);
  expect(state.sent).toHaveLength(2);
  expect(state.sent[0].same_server_confirmed).toBeUndefined();
  expect(state.sent[1]).toMatchObject({ cluster_id: CLUSTER, endpoint: ENDPOINT, same_server_confirmed: true });
});

/** The Access Requests section, with a server that keeps the list and answers from it. */
async function openAnswers(page, { role = "partner", requests = [], viewers = [], onAnswer } = {}) {
  await authenticate(page.context(), role);
  const api = await installSettingsFixtures(page, role, { api: { accessRequestsPage: true } });
  const state = { list: { requests, viewers }, sent: [] };
  await page.route(/\/api\/v1\/cluster-access\/to-answer$/, (route) => route.fulfill({ json: state.list }));
  await page.route(/\/api\/v1\/cluster-access\/(requests|viewers)\/.+/, (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1/cluster-access/", "");
    state.sent.push({ method: request.method(), path, body: request.postDataJSON() });
    return onAnswer(route, state);
  });
  await page.goto(ACCESS_REQUESTS_HREF);
  return { api, state };
}

test("the owner compares the code and gives View Only, which is preselected", async ({ page }, testInfo) => {
  const { api, state } = await openAnswers(page, {
    requests: [asked()],
    onAnswer: (route, current) => {
      current.list = { requests: [], viewers: [viewer({ user_email: "bob@example.com", request_id: asked().id })] };
      return route.fulfill({ json: current.list });
    },
  });
  const row = page.getByTestId("access-request-row");
  await expect(row).toContainText("bob@example.com");
  await expect(row).toContainText("Needs Your Answer");
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "owner-list");

  await row.getByRole("button", { name: /^Approve/ }).click();
  const dialog = page.getByRole("dialog", { name: "Give bob@example.com Access?" });
  await expect(dialog.getByRole("radio", { name: /View Only/ })).toBeChecked();
  await expect(dialog).toContainText("K7 42");
  await expect(dialog).toContainText("customers' projects included");
  await capture(page, testInfo, "owner-approve-view");
  await dialog.getByRole("button", { name: "Approve Access" }).dblclick();

  await expect(dialog).toHaveCount(0);
  await expect(page.getByTestId("cluster-viewer-row")).toContainText("View Only");
  // The row that opened the dialog is gone, so the keyboard goes to the list's heading.
  await expect(page.getByRole("heading", { name: "Access Requests", exact: true })).toBeFocused();
  expect(state.sent).toEqual([{ method: "POST", path: `requests/${asked().id}/approve`, body: { level: "view" } }]);
  await expectCleanSettingsHarness(api);
});

test("Full Access on a synced organization says what comes with it and who can undo it", async ({ page }, testInfo) => {
  const { state } = await openAnswers(page, {
    requests: [asked({ organizations: [SYNCED] })],
    onAnswer: (route, current) => {
      current.list = { requests: [asked({ organizations: [SYNCED], state: "delivering", level: "full" })], viewers: [] };
      return route.fulfill({ json: current.list });
    },
  });
  await page.getByRole("button", { name: /^Approve/ }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("radio", { name: /Full Access/ }).check();
  await expect(dialog).toContainText("customers, earnings and payouts in OrcaHub");
  await expect(dialog).toContainText("ask an OrcaHub administrator");
  await capture(page, testInfo, "owner-approve-full");
  await dialog.getByRole("button", { name: "Approve Access" }).click();
  await expect(page.getByTestId("access-request-row")).toContainText("Sending to OrcaHub");
  expect(state.sent[0].body).toEqual({ level: "full" });
});

test("with several registering organizations the owner has to say which one answers", async ({ page }) => {
  const { state } = await openAnswers(page, {
    requests: [asked({ organizations: [ACME, { ...SYNCED, full_access_blocked: "needs_partner" }] })],
    role: "admin",
    onAnswer: (route, current) => {
      current.list = { requests: [], viewers: [] };
      return route.fulfill({ json: current.list });
    },
  });
  await page.getByRole("button", { name: /^Approve/ }).click();
  const dialog = page.getByRole("dialog", { name: "Give bob@example.com Access?" });
  await expect(dialog.getByRole("button", { name: "Approve Access" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "Approve Access" })).toHaveAccessibleDescription(/Choose the one you answer for/);
  await dialog.getByRole("combobox", { name: "Answer for" }).click();
  await page.getByRole("option", { name: "Nusantara Cloud" }).click();
  await expect(dialog.getByRole("radio", { name: /Full Access/ })).toBeDisabled();
  await expect(dialog).toContainText("only one of its partners can give Full Access");
  await dialog.getByRole("button", { name: "Approve Access" }).click();
  await expect.poll(() => state.sent.length).toBe(1);
  expect(state.sent[0].body).toEqual({ level: "view", organization_id: 4 });
});

test("an answer that came second stays in the dialog and says so", async ({ page }) => {
  await openAnswers(page, {
    requests: [asked()],
    onAnswer: (route) => route.fulfill({
      status: 409, json: { detail: { error: "already_answered", message: "Someone else already answered this request." } },
    }),
  });
  await page.getByRole("button", { name: /^Decline/ }).click();
  const dialog = page.getByRole("dialog", { name: "Decline This Request?" });
  await expect(dialog).toContainText(`For cluster ${CLUSTER}.`);
  await dialog.getByRole("button", { name: "Decline Request" }).click();
  await expect(dialog).toContainText("Someone else already answered this request.");
});

test("a stuck approval says why, and Retry asks OrcaHub again", async ({ page }, testInfo) => {
  const stuck = asked({ organizations: [SYNCED], state: "failed", level: "full", reason: "approver_not_allowed", can_retry: true });
  const { state } = await openAnswers(page, {
    requests: [stuck],
    onAnswer: (route, current) => {
      current.list = { requests: [{ ...stuck, state: "delivering", reason: null, can_retry: false }], viewers: [] };
      return route.fulfill({ json: current.list });
    },
  });
  const row = page.getByTestId("access-request-row");
  await expect(row).toContainText("is not a partner of this organization there");
  await capture(page, testInfo, "owner-failed");
  await row.getByRole("button", { name: /^Retry/ }).click();
  await expect(row).toContainText("Sending to OrcaHub");
  await expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);
  expect(state.sent.map((entry) => entry.path)).toEqual([`requests/${stuck.id}/retry`]);
});

test("an approval no connection can carry says so while it is still being sent", async ({ page }) => {
  await openAnswers(page, {
    requests: [asked({ organizations: [SYNCED], state: "delivering", level: "full", reason: "no_usable_key" })],
  });
  await expect(page.getByTestId("access-request-row")).toContainText("Check them under Settings, Integrations");
});

test("the longest cluster ID and address leave the status and the buttons on the screen", async ({ page }, testInfo) => {
  const long = `${"a".repeat(31)}-${"b".repeat(31)}`;
  await openAnswers(page, { requests: [asked({
    cluster_id: long, requester_email: `${"someone.with.a.long.name".repeat(2)}@subdomain.example.com`,
    organizations: [{ ...ACME, name: "An organization whose name is much longer than a phone is wide" }],
  })] });
  const row = page.getByTestId("access-request-row");
  await expect(row).toContainText(long);
  // Measured, not scrolled to: the table scrolls sideways on its own and would hide the problem.
  const width = page.viewportSize().width;
  for (const name of [/^Approve/, /^Decline/]) {
    const box = await row.getByRole("button", { name }).boundingBox();
    expect(box.x + box.width).toBeLessThanOrEqual(width);
  }
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "owner-long-names");
});

test("the owner raises or removes someone who may only look", async ({ page }) => {
  const { state } = await openAnswers(page, {
    viewers: [viewer()],
    onAnswer: (route, current) => {
      if (route.request().method() === "DELETE") {
        current.list = { requests: [], viewers: [] };
        return route.fulfill({ status: 204, body: "" });
      }
      return route.fulfill({ json: current.list });
    },
  });
  const row = page.getByTestId("cluster-viewer-row");
  await row.getByRole("button", { name: /^Give Full Access/ }).click();
  const raise = page.getByRole("dialog", { name: "Give carol@example.com Full Access?" });
  await expect(raise.getByRole("radio")).toHaveCount(0);
  await raise.getByRole("button", { name: "Give Full Access" }).click();
  await expect.poll(() => state.sent.length).toBe(1);
  expect(state.sent[0]).toEqual({ method: "POST", path: `requests/${viewer().request_id}/approve`, body: { level: "full" } });

  await row.getByRole("button", { name: /^Remove/ }).click();
  await page.getByRole("dialog", { name: "Remove View Only Access?" }).getByRole("button", { name: "Remove Access" }).click();
  await expect(page.getByText("No access requests")).toBeVisible();
  expect(state.sent[1]).toMatchObject({ method: "DELETE", path: "viewers/9" });
});

test("the Clusters page points at a waiting request and marks a View Only cluster", async ({ page }, testInfo) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner", { myClusterAccess: { view_only_clusters: [CLUSTER] } });
  const cluster = (cluster_id, display_name) => ({
    cluster_id, display_name, endpoint: "https://203.0.113.40:8443", status: "online", cluster_type: "lxd", has_credentials: true,
  });
  await page.route(/\/api\/v1\/cluster-access\/to-answer$/, (route) => route.fulfill({
    json: { requests: [asked({ cluster_id: "own-cluster" })], viewers: [] },
  }));
  await page.route(/\/api\/v1\/clusters(\?.*)?$/, (route) => route.fulfill({
    json: { clusters: [cluster(CLUSTER, "Jakarta Edge"), cluster("own-cluster", "Own Cluster")], total: 2 },
  }));
  await page.goto("/inventory/clusters");

  const notice = page.getByTestId("cluster-access-notice");
  await expect(notice).toContainText("bob@example.com wants access to own-cluster.");
  await expect(notice.getByRole("link", { name: "Review Request" })).toHaveAttribute("href", ACCESS_REQUESTS_HREF);
  const viewed = page.getByRole("row").filter({ hasText: "Jakarta Edge" });
  await expect(viewed).toContainText("View Only");
  for (const button of await viewed.getByRole("button").all()) {
    if (await button.getAttribute("title") === "You have View Only access to this cluster") await expect(button).toBeDisabled();
  }
  for (const name of ["Set Location", "Check Authentication", "Remove Cluster"]) {
    await expect(viewed.getByRole("button", { name, exact: true })).toBeDisabled();
  }
  await expect(viewed.getByTitle("You have View Only access to this cluster")).not.toHaveCount(0);
  const own = page.getByRole("row").filter({ hasText: "Own Cluster" });
  await expect(own.getByTitle("Remove Cluster")).toBeEnabled();
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "clusters-page");
});
