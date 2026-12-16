const { test, expect } = require("@playwright/test");

// A customer opens a console link an integration key minted (POST /integrations/console-tickets).
// Nobody is signed in: the page spends the one-time token from the fragment, keeps the session for
// this tab, mints socket tickets from it, and says plainly what happened when the console cannot
// open. It never offers a dashboard sign-in.

const TOKEN = "e2e-console-link-token-0123456789abcdef";
const SESSION = "e2e-console-session-0123456789abcdefghij";

function sessionBody(overrides = {}) {
  return {
    session: SESSION,
    expires_at: Date.now() / 1000 + 4 * 3600,
    kind: "terminal",
    console_type: null,
    instance: "web-1",
    instance_type: "container",
    ...overrides,
  };
}

/**
 * The two console-link endpoints and the terminal socket, recorded. `redeem` answers the redeem;
 * `onSocket` drives each socket after the client's first frame.
 */
async function openLink(page, { hash = `#${TOKEN}`, redeem, tickets, onSocket } = {}) {
  const state = { redeems: [], ticketMints: [], sockets: [], other: [] };
  await page.route("**/api/v1/console-launch/redeem", async (route) => {
    const request = route.request();
    state.redeems.push({ body: request.postDataJSON(), cookie: request.headers()["cookie"] ?? null });
    await (redeem ? redeem(route, state.redeems.length) : route.fulfill({ status: 201, json: sessionBody() }));
  });
  await page.route("**/api/v1/console-launch/tickets", async (route) => {
    state.ticketMints.push(route.request().postDataJSON());
    const n = state.ticketMints.length;
    await (tickets
      ? tickets(route, n)
      : route.fulfill({ status: 201, json: { ticket: `e2e-link-ticket-${n}`, tickets: null, expires_in: 30 } }));
  });
  // Anything else under /api/v1 would be the dashboard's own data, which this page never reads.
  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/console-launch/")) return route.fallback();
    state.other.push(url);
    await route.fulfill({ status: 404, json: { detail: "not in this spec" } });
  });
  await page.routeWebSocket(/\/api\/v1\/console-launch\/ws\//, (socket) => {
    state.sockets.push(new URL(socket.url()));
    socket.onMessage(() => onSocket?.(socket, state.sockets.length));
  });
  await page.goto(`/console-launch${hash}`, { waitUntil: "domcontentloaded" });
  return state;
}

function ready(socket) {
  socket.send(JSON.stringify({ type: "session", session_id: "e2e-session-1" }));
  socket.send(JSON.stringify({ type: "ready" }));
}

test("a console link opens the instance's terminal without a sign-in", async ({ page }) => {
  const state = await openLink(page, { onSocket: (socket) => ready(socket) });

  await expect(page.getByRole("heading", { name: "web-1" })).toBeVisible();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  await expect(page.getByText(/^Session ends at /)).toBeVisible();

  expect(state.redeems).toHaveLength(1);
  expect(state.redeems[0].body).toEqual({ token: TOKEN });
  expect(state.redeems[0].cookie).toBeNull();
  // The token leaves the address bar, and the router does not write it back on a later commit.
  await expect.poll(() => new URL(page.url()).hash).toBe("");
  expect(await page.evaluate(() => window.location.href)).not.toContain(TOKEN);
  expect(state.ticketMints).toEqual([{ session: SESSION }]);
  // The socket URL carries the ticket alone: the page never holds the cluster or project.
  expect(state.sockets[0].pathname).toBe("/api/v1/console-launch/ws/terminal");
  expect([...state.sockets[0].searchParams.keys()]).toEqual(["ticket"]);
  expect(state.sockets[0].searchParams.get("ticket")).toBe("e2e-link-ticket-1");
  expect(state.other).toEqual([]);
  await expect(page.getByRole("button", { name: /sign in/i })).toHaveCount(0);
});

test("a reload reconnects from this tab's session without spending a link", async ({ page }) => {
  const state = await openLink(page, { onSocket: (socket) => ready(socket) });
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();

  page.on("dialog", (dialog) => dialog.accept());
  await page.reload({ waitUntil: "domcontentloaded" });

  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  expect(state.redeems).toHaveLength(1);
  expect(state.ticketMints.length).toBeGreaterThanOrEqual(2);
});

test("a used or expired link says so and offers no way around it", async ({ page }) => {
  const state = await openLink(page, {
    redeem: (route) =>
      route.fulfill({
        status: 401,
        json: { detail: { code: "link_invalid", message: "This console link has already been used or has expired." } },
      }),
  });

  await expect(page.getByRole("heading", { name: "Console Not Available" })).toBeVisible();
  await expect(page.getByText(/already been used or has expired/)).toBeVisible();
  await expect(page.getByRole("button")).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe("");
  expect(state.sockets).toHaveLength(0);
});

test("a page opened without a link explains where consoles come from", async ({ page }) => {
  const state = await openLink(page, { hash: "" });
  await expect(page.getByText(/opens from a console link/)).toBeVisible();
  expect(state.redeems).toHaveLength(0);
});

test("a malformed fragment is not sent anywhere", async ({ page }) => {
  const state = await openLink(page, { hash: "#<script>alert(1)</script>" });
  await expect(page.getByText(/opens from a console link/)).toBeVisible();
  expect(state.redeems).toHaveLength(0);
  // The router write that clears it can land just after the sentence renders.
  await expect.poll(() => new URL(page.url()).hash).toBe("");
});

test("no answer to the redeem offers Try Again, which uses the same link", async ({ page }) => {
  const state = await openLink(page, {
    redeem: (route, n) => (n === 1 ? route.abort("connectionrefused") : route.fulfill({ status: 201, json: sessionBody() })),
    onSocket: (socket) => ready(socket),
  });

  await page.getByRole("button", { name: "Try Again" }).click();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  expect(state.redeems.map((r) => r.body.token)).toEqual([TOKEN, TOKEN]);
});

test("a key that loses access closes the console with a plain sentence", async ({ page }) => {
  await openLink(page, {
    onSocket: (socket, n) => {
      if (n > 1) return;
      ready(socket);
      setTimeout(() => socket.close({ code: 4403, reason: "access_revoked:access_ended" }), 300);
    },
  });

  await expect(page.getByRole("status").filter({ hasText: "Access to this instance was revoked." })).toBeVisible();
  await expect(page.getByRole("button", { name: /sign in/i })).toHaveCount(0);
});

for (const [label, status, code, sentence] of [
  ["the key lost access", 403, "access_ended", "This console is no longer available to you."],
  ["the server ended the session", 401, "session_ended", "This console session has ended. Open the console again from where you started."],
]) {
  test(`a ticket refused for good ends the page when ${label}`, async ({ page }) => {
    let minted = 0;
    await openLink(page, {
      tickets: (route) => {
        minted += 1;
        return route.fulfill({ status, json: { detail: { code, message: sentence } } });
      },
    });

    // The ended page, in the server's words: no console chrome, no Reconnect that cannot work.
    await expect(page.getByRole("heading", { name: "Console Session Ended" })).toBeVisible();
    await expect(page.getByText(sentence)).toBeVisible();
    await expect(page.getByRole("button", { name: /reconnect|sign in|try again/i })).toHaveCount(0);
    expect(minted, "a refusal for good is not asked again").toBe(1);
    // And the tab forgets the session: a reload opens nothing.
    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByText(/opens from a console link/)).toBeVisible();
  });
}

test("an outage at the ticket step keeps the console page and tries again", async ({ page }) => {
  let minted = 0;
  await openLink(page, {
    tickets: (route, n) => {
      minted = n;
      return n === 1
        ? route.fulfill({ status: 503, json: { detail: { code: "unavailable", message: "The console service is busy." } } })
        : route.fulfill({ status: 201, json: { ticket: `e2e-link-ticket-${n}`, tickets: null, expires_in: 30 } });
    },
    onSocket: (socket) => ready(socket),
  });

  await expect(page.getByText("Connected", { exact: true })).toBeVisible({ timeout: 20_000 });
  expect(minted).toBeGreaterThan(1);
  await expect(page.getByRole("heading", { name: "Console Session Ended" })).toHaveCount(0);
});

test("the session's end replaces the console with an ended page", async ({ page }) => {
  await openLink(page, {
    redeem: (route) => route.fulfill({ status: 201, json: sessionBody({ expires_at: Date.now() / 1000 + 3 }) }),
    onSocket: (socket) => ready(socket),
  });

  await expect(page.getByText(/^Session ends in 1m$/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Console Session Ended" })).toBeVisible({ timeout: 10_000 });
  await page.reload({ waitUntil: "domcontentloaded" });
  await expect(page.getByText(/opens from a console link/)).toBeVisible();
});
