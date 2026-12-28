const { test, expect } = require("@playwright/test");

// Mini can give console links an address of their own (PUBLIC_CONSOLE_URL). The page there must stay
// on it: a socket on the dashboard's address would ask the customer for a certificate.

test("the console page opens its socket on the address it was opened on", async ({ page }) => {
  const sockets = [];
  await page.route("**/api/v1/console-launch/redeem", (route) => route.fulfill({
    status: 201,
    json: {
      session: "e2e-console-session-0123456789abcdefghij", expires_at: Date.now() / 1000 + 3600,
      kind: "terminal", console_type: null, instance: "web-1", instance_type: "container",
    },
  }));
  await page.route("**/api/v1/console-launch/tickets", (route) => route.fulfill({
    status: 201, json: { ticket: "e2e-link-ticket", tickets: null, expires_in: 30 },
  }));
  await page.routeWebSocket(/\/api\/v1\/console-launch\/ws\//, (socket) => {
    sockets.push(new URL(socket.url()));
    socket.onMessage(() => socket.send(JSON.stringify({ type: "ready" })));
  });
  await page.goto("/console-launch#e2e-console-link-token-0123456789abcdef", { waitUntil: "domcontentloaded" });
  await expect.poll(() => sockets.length).toBeGreaterThan(0);
  expect(sockets[0].host).toBe(new URL(page.url()).host);
});
