const { test, expect } = require("@playwright/test");
const { authenticate, expectCleanHarness, installApiFixtures } = require("./support/fixtures.cjs");
const { installBranding } = require("./support/illustrations.cjs");
const { installTaskFixtures } = require("./support/task-fixtures.cjs");

// Every control answers to the keyboard and has a name a screen reader can say.

const REGION = {
  region_id: "id-3174", region_name: "Jakarta Selatan", country_code: "ID", country_name: "Indonesia",
  city: "Jakarta Selatan", province: "Daerah Khusus Ibukota Jakarta", latitude: -6.2615, longitude: 106.8106,
  continent: "AS", facility_name: null, facility_provider: null, node_count: 1, instance_count: 3,
  instance_running: 2, hardware: null,
  nodes: [{ cluster_id: "cluster-a", display_name: "Cluster A", status: "online", node_type: "lxd", hardware: null }],
};
const REGIONS = {
  regions: [REGION], total_nodes: 1, total_instances: 3, total_cpu: null, total_memory: null,
  total_storage: null, total_gpu: null, total_gpu_cards: null, total_gpu_integrated: null,
};

async function expectNamed(page, scope) {
  const nameless = await scope.evaluate((root) =>
    [...root.querySelectorAll("button, a[href], input[type=range], [role=progressbar]")]
      .filter((el) => el.checkVisibility())
      .filter((el) => {
        const named = el.getAttribute("aria-label") || el.getAttribute("aria-labelledby") || el.title || el.labels?.length;
        // innerText leaves out text hidden with display:none, as a screen reader does.
        // A picker's text is its value, never its name.
        return !named && (el.getAttribute("role") === "combobox" || !el.innerText.trim());
      })
      .map((el) => el.outerHTML.slice(0, 160)));
  expect(nameless).toEqual([]);
}

// Controls that name a panel nobody can find. A closed combobox or popup may name what it will
// open: axe reads aria-controls the same way.
async function pointsNowhere(scope) {
  return scope.evaluate((root) =>
    [...root.querySelectorAll("[aria-controls]:not([role=combobox], [aria-haspopup][aria-expanded=false])")]
      .filter((el) => !document.getElementById(el.getAttribute("aria-controls")))
      .map((el) => el.textContent.trim() || el.getAttribute("aria-label")));
}

async function tabTo(page, target) {
  for (let i = 0; i < 80; i += 1) {
    await page.keyboard.press("Tab");
    if (await target.evaluate((el) => el === document.activeElement)) return;
  }
  throw new Error("Tab never reached the control");
}

test("a region opens and closes from the keyboard, and anywhere on its header with a mouse", async ({ page }) => {
  await authenticate(page.context(), "tenant");
  const api = await installApiFixtures(page, "tenant", { regionsOverview: () => REGIONS });
  await page.goto("/regions");
  const card = page.locator("#region-card-id-3174");
  const header = card.getByRole("button", { name: "Jakarta Selatan" });
  await expect(header).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("heading", { level: 3, name: /Jakarta Selatan/ })).toBeVisible();

  await header.focus();
  await page.keyboard.press("Enter");
  await expect(header).toHaveAttribute("aria-expanded", "true");
  await expect(card).toContainText("Cluster A");
  await page.keyboard.press("Space");
  await expect(header).toHaveAttribute("aria-expanded", "false");

  // The counts sit at the far end of the header, well away from the region's name.
  const counts = await card.getByText("1 cluster", { exact: true }).boundingBox();
  await page.mouse.click(counts.x + counts.width / 2, counts.y + counts.height / 2);
  await expect(header).toHaveAttribute("aria-expanded", "true");
  await expectCleanHarness(api);
});

test("Advanced Options on the create form opens from the keyboard", async ({ page }) => {
  await authenticate(page.context(), "admin");
  const api = await installApiFixtures(page, "admin", {
    snapshotInstancePage: true, instanceCreatePage: true, instanceWritePolicyMode: "full",
  });
  await page.goto("/inventory/instances/create?node=cluster-a&type=container&project=tenant-a");
  const header = page.getByRole("button", { name: "Advanced Options" });
  await expect(header).toHaveAttribute("aria-expanded", "false");
  await header.scrollIntoViewIfNeeded();
  await page.getByText("GPU Passthrough").click();
  await tabTo(page, header);
  await page.keyboard.press("Enter");
  await expect(header).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByText("Security Policies")).toBeVisible();
  await expectNamed(page, page.locator("main"));
  // Opening a section inside the form must not send the form.
  expect(api.requests.filter((r) => r.method === "POST" && r.path === "/instances")).toEqual([]);

  const box = await header.boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + 6);
  await expect(header).toHaveAttribute("aria-expanded", "false");
  await expectCleanHarness(api);
});

test("the project form names every control", async ({ page }) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  await page.goto("/create");
  await expect(page.getByRole("combobox", { name: "Target Cluster" })).toBeVisible();
  await expectNamed(page, page.locator("main"));
});

test("the ISO picker on the create form is named", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin", {
    snapshotInstancePage: true, instanceCreatePage: true, instanceWritePolicyMode: "full",
  });
  await page.goto("/inventory/instances/create?node=cluster-a&type=vm&project=tenant-a");
  await page.getByRole("button", { name: /^From ISO/ }).click();
  await expect(page.getByRole("combobox", { name: "Boot ISO *" })).toBeVisible();
  await expectNamed(page, page.locator("main"));
});

test("the upload dialogs name every control", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin");
  await page.route(/\/api\/v1\/images(\?.*)?$/, (route) => route.fulfill({ json: [{ host: "cluster-a", images: [], total: 0 }] }));
  await page.route(/\/api\/v1\/storage\/volumes(\?.*)?$/, (route) => route.fulfill({ json: { volumes: [], total: 0, nodes: ["cluster-a"], unreachable_nodes: [] } }));
  for (const [url, title, pickers] of [
    ["/inventory/images", "Upload Image", ["Cluster *", "Image Type *"]],
    ["/inventory/iso-images", "Upload ISO", ["Cluster *"]],
  ]) {
    await page.goto(url);
    await page.getByRole("button", { name: title }).click();
    const dialog = page.getByRole("dialog", { name: title });
    for (const name of pickers) await expect(dialog.getByRole("combobox", { name })).toBeVisible();
    await expectNamed(page, dialog);
  }
});

test("each tab of My Keys points at the list it shows", async ({ page }) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner");
  const key = (id, is_expired) => ({
    id, name: id, node: "cluster-a", project: "default", auth_level: "standard", is_expired,
    created_at: "2026-01-01T00:00:00Z", expires_at: is_expired ? "2026-02-01T00:00:00Z" : null,
  });
  await page.route(/\/api\/v1\/my-keys(\?.*)?$/, (route) =>
    route.fulfill({ json: { keys: [key("laptop", false), key("old-laptop", true)], total: 2 } }));
  await page.goto("/my-keys");
  for (const [name, shown, hidden] of [[/^Expired/, "old-laptop", "laptop"], [/^Active/, "laptop", "old-laptop"], [/^All/, "old-laptop", null]]) {
    const tab = page.getByRole("tab", { name });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
    const panel = page.getByRole("tabpanel", { name });
    await expect(panel).toHaveAttribute("id", await tab.getAttribute("aria-controls"));
    await expect(panel.getByRole("cell", { name: shown, exact: true })).toBeVisible();
    if (hidden) await expect(panel.getByRole("cell", { name: hidden, exact: true })).toHaveCount(0);
  }
});

test("the chart controls and usage bars on Monitoring are named", async ({ page }) => {
  await authenticate(page.context(), "partner");
  await installApiFixtures(page, "partner", { monitoringInstanceList: true });
  await page.goto("/inventory/monitoring");
  const zoomIn = page.getByRole("button", { name: "Zoom In" });
  await expect(zoomIn).toBeVisible();
  for (const name of ["Pan Left (Earlier)", "Zoom Out", "Pan Right (Recent)"]) {
    await expect(page.getByRole("button", { name })).toBeVisible();
  }
  await expectNamed(page, page.locator("main"));
});

test("the opacity sliders in Personalization are named", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin");
  await page.goto("/settings/personalization");
  const slider = page.getByRole("slider").first();
  await expect(slider).toBeVisible();
  for (const each of await page.getByRole("slider").all()) await expect(each).toHaveAccessibleName(/\S/);
});

test("Registered Clusters keeps its link names at phone width", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin");
  await page.route(/\/api\/v1\/clusters(\?.*)?$/, (route) => route.fulfill({ json: { clusters: [], total: 0 } }));
  await page.goto("/inventory/clusters");
  await expect(page.getByRole("heading", { level: 1, name: "Registered Clusters" })).toBeVisible();
  await expect(page.locator("main").getByRole("link", { name: "Certificates" }).first()).toBeVisible();
  await expectNamed(page, page.locator("main"));
});

test("the task dock names a panel only while it shows one", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installTaskFixtures(page, "admin");
  await page.goto("/inventory/instances");
  const dock = page.getByTestId("task-dock");
  const dangling = () => pointsNowhere(dock);
  const caret = dock.getByRole("button", { name: /(Expand|Collapse) task panel/ });
  await expect(caret).toBeVisible();
  if ((await caret.getAttribute("aria-expanded")) === "true") await caret.click();
  await expect(caret).toHaveAttribute("aria-expanded", "false");
  expect(await dangling()).toEqual([]);

  for (const [name, filtered] of [[/^Tasks/, true], [/^Queue/, false], ["Cluster Log", true]]) {
    const tab = dock.getByRole("tab", { name });
    await tab.click();
    await expect(caret).toHaveAttribute("aria-expanded", "true");
    await expect(dock.getByRole("tabpanel")).toHaveAttribute("id", (await tab.getAttribute("aria-controls")) ?? "none");
    expect(await dangling()).toEqual([]);
    if (!filtered) continue;
    // The filters arrive with the rows. An open one has to name a panel that is there.
    const filter = dock.locator('[data-filter-field="Cluster"]');
    await filter.click();
    await expect(filter).toHaveAttribute("aria-expanded", "true");
    expect(await dangling()).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(filter).toHaveAttribute("aria-expanded", "false");
  }
});

test("the instance name is held to its rule by the browser", async ({ page }) => {
  await authenticate(page.context(), "admin");
  await installApiFixtures(page, "admin", {
    snapshotInstancePage: true, instanceCreatePage: true, instanceWritePolicyMode: "full",
  });
  await page.goto("/inventory/instances/create?node=cluster-a&type=container&project=tenant-a");
  // A pattern the browser cannot compile is skipped, and every name passes.
  const patterns = await page.locator("input[pattern]").evaluateAll((inputs) => inputs.map((el) => {
    try {
      return new RegExp(el.pattern, "v") && null;
    } catch (error) {
      return `${el.id}: ${error.message}`;
    }
  }));
  expect(patterns.length).toBeGreaterThan(0);
  expect(patterns.filter(Boolean)).toEqual([]);
  const name = page.getByLabel("Instance Name *");
  for (const [value, refused] of [["web-1", false], ["web-", false], ["1web", true], ["my_vm", true], ["my vm", true], ["-web", true]]) {
    await name.fill(value);
    expect(await name.evaluate((el) => el.validity.patternMismatch), value).toBe(refused);
  }
});

// The shipped accent, two an operator is likely to pick, and one that carries dark text.
for (const accent of [null, "#ed1c24", "#22c55e", "#ffcb05"]) {
  test(`text on a button reads with the accent ${accent ?? "it ships with"}`, async ({ page }) => {
    await authenticate(page.context(), "admin");
    await installApiFixtures(page, "admin");
    if (accent) await installBranding(page, "admin", { organization: { colors: { accentColor: accent } } });
    // Text against its own fill, as the browser paints both.
    const measured = (scope) => scope.evaluateAll((buttons) => {
      const lum = (color) => color.match(/[\d.]+/g).slice(0, 3).map((v) => v / 255)
        .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
      return buttons.map((el) => {
        const { color, backgroundColor } = getComputedStyle(el);
        const [text, fill] = [lum(color), lum(backgroundColor)];
        return (Math.max(text, fill) + 0.05) / (Math.min(text, fill) + 0.05);
      });
    });
    await page.route(/\/api\/v1\/clusters(\?.*)?$/, (route) => route.fulfill({ json: { clusters: [], total: 0 } }));
    await page.goto("/inventory/clusters");
    const register = page.getByRole("button", { name: /^Register/ });
    await expect(register).toBeEnabled();
    // The organization's accent has arrived and the button has finished changing colour.
    await expect(page.locator("html")).toHaveAttribute("style", new RegExp(accent ?? "#8467e4", "i"));
    await page.waitForTimeout(300);
    expect((await measured(register))[0]).toBeGreaterThanOrEqual(4.5);
    const atRest = await register.evaluate((el) => getComputedStyle(el).backgroundColor);
    await register.hover();
    await expect(register).not.toHaveCSS("background-color", atRest);
    await page.waitForTimeout(300);
    expect((await measured(register))[0]).toBeGreaterThanOrEqual(4.5);
  });
}
