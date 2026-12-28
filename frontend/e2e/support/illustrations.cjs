const { expect } = require("@playwright/test");
const { BASE_URL, namesActor } = require("./fixtures.cjs");

// What the illustration specs share: the organization's choice, and the rules every scene keeps.

const SCENE = '[data-slot="card-illustration"]';
const FALLBACK = '[data-slot="illustration-fallback"]';
const HINT = "orcastra-personalization";
// Scenes are off by default, so a spec that looks at them has the organization turn them on.
const SHOWN = { organization: { illustrations: "show" } };

/**
 * The preference reads, and the organization's branding row with its write, answered from state the
 * way services/branding applies them: a PUT replaces the organization's settings and moves the
 * version, so the sidebar and the hint re-read. Registered after installApiFixtures, so these routes
 * answer first.
 */
async function installBranding(page, role, { organization = {} } = {}) {
  const state = { organization: { ...organization }, revision: 0, writes: [], foreignActor: [] };
  const version = () => `e2e-illustrations-${state.revision}`;
  const orgRow = () => ({
    organization_id: 17,
    settings: state.organization,
    updated_by: null,
    updated_at: null,
    effective: state.organization,
    inherits_from: "default",
    provider: null,
    followers_count: 0,
    version: version(),
  });
  const watch = (route) => {
    if (!namesActor(route.request(), role)) state.foreignActor.push(route.request().url());
  };
  await page.route("**/api/v1/user-preferences", (route) => {
    watch(route);
    return route.request().method() === "GET"
      ? route.fulfill({ json: { theme: "system", lastModified: null } })
      : route.fallback();
  });
  await page.route("**/api/v1/organizations/my-preferences", (route) => {
    watch(route);
    return route.fulfill({ json: { organization_id: 17, subject: "organization", source: "organization", settings: state.organization, updated_at: null, version: version() } });
  });
  await page.route("**/api/v1/organizations/my-preferences/version", (route) => {
    watch(route);
    return route.fulfill({ json: { organization_id: 17, updated_at: null, version: version() } });
  });
  await page.route(/\/api\/v1\/organizations$/, (route) => {
    watch(route);
    return route.request().method() === "GET"
      ? route.fulfill({ json: [{ id: 17, name: "QA organization", is_member: true }] })
      : route.fallback();
  });
  await page.route("**/api/v1/organizations/17/preferences", (route) => {
    watch(route);
    const method = route.request().method();
    if (method === "GET") return route.fulfill({ json: orgRow() });
    if (method !== "PUT") return route.fallback();
    const body = route.request().postDataJSON();
    state.writes.push(body);
    state.organization = { ...body.settings };
    state.revision += 1;
    return route.fulfill({ json: orgRow() });
  });
  return state;
}

async function hint(context, choice) {
  await context.addCookies([{ name: HINT, value: encodeURIComponent(JSON.stringify({ il: choice })), url: BASE_URL, sameSite: "Lax" }]);
}

function visibleScenes(page) {
  return page.locator(SCENE).evaluateAll((nodes) =>
    nodes.filter((node) => getComputedStyle(node).display !== "none" && node.getBoundingClientRect().width > 0).length);
}

async function expectDecorative(page) {
  const report = await page.locator(SCENE).evaluateAll((nodes) => nodes.map((node) => ({
    ariaHidden: node.getAttribute("aria-hidden"),
    focusable: node.getAttribute("focusable"),
    tabStops: node.querySelectorAll("a, button, input, [tabindex]").length,
    text: node.textContent.trim(),
    pointer: getComputedStyle(node).pointerEvents,
  })));
  expect(report.length, "the page draws scenes").toBeGreaterThan(0);
  for (const scene of report) {
    expect(scene).toEqual({ ariaHidden: "true", focusable: "false", tabStops: 0, text: "", pointer: "none" });
  }
}

/**
 * Every visible scene sits in its own slot at least 12px inside its card and covers no text in it:
 * each text run's box (a Range over the text node, so a long label is measured where it wraps)
 * against the scene's box. A poster is the exception to the inset: its panel meets the card's edge
 * exactly, and the card clips it.
 */
async function expectFitted(page) {
  const problems = await page.locator(SCENE).evaluateAll((nodes) => nodes
    .filter((node) => getComputedStyle(node).display !== "none" && node.getBoundingClientRect().width > 0)
    .flatMap((node) => {
      const card = node.closest(".rounded-xl, .rounded-lg");
      if (!card) return ["a scene outside any card"];
      const s = node.getBoundingClientRect();
      const c = card.getBoundingClientRect();
      const out = [];
      const panel = node.closest('[data-slot="illustration-panel"]');
      if (panel) {
        const p = panel.getBoundingClientRect();
        const gaps = [p.top - c.top, c.right - p.right].map((gap) => Math.abs(gap - 1));
        if (Math.max(...gaps) > 1) out.push(`a poster panel stands ${gaps.map(Math.round)}px off its card's edge`);
        if (getComputedStyle(card).overflow !== "hidden") out.push("a card does not clip its poster");
        if (Math.abs(s.width - p.width) > 1 || Math.abs(s.height - p.height) > 1) out.push("a poster does not fill its panel");
      }
      const inset = panel ? 12 : Math.min(s.left - c.left, c.right - s.right, s.top - c.top, c.bottom - s.bottom);
      if (inset < 12) out.push(`a ${Math.round(s.width)}px scene is ${Math.round(inset)}px from its card's edge`);
      const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
      for (let text = walker.nextNode(); text; text = walker.nextNode()) {
        if (!text.textContent.trim() || node.contains(text)) continue;
        const range = document.createRange();
        range.selectNodeContents(text);
        for (const r of range.getClientRects()) {
          const overlap = Math.min(r.right, s.right) - Math.max(r.left, s.left) > 1 && Math.min(r.bottom, s.bottom) - Math.max(r.top, s.top) > 1;
          if (overlap) out.push(`"${text.textContent.trim().slice(0, 30)}" sits under a scene`);
        }
      }
      return out;
    }));
  expect(problems).toEqual([]);
}

module.exports = { SCENE, FALLBACK, HINT, SHOWN, installBranding, hint, visibleScenes, expectDecorative, expectFitted };
