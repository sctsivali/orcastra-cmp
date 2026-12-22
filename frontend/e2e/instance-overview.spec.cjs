const { test, expect } = require("@playwright/test");
const {
  authenticate, capture, expectCleanHarness, expectNoHorizontalOverflow, installApiFixtures,
} = require("./support/fixtures.cjs");

// The Overview tab answers "what is this machine" from the row, and "what is it doing" from the
// live reading, which stops as soon as neither Overview nor Metrics is open.

const NIC = { network: null, parent: null, mac: null, ipv4: null, ipv6: null, fixed_ipv4: null, fixed_ipv6: null };
const KNOWN = {
  cpu: { value: "4", source: "explicit" },
  memory: { value: "8GiB", source: "inherited" },
  root_disk: { value: "80GiB", pool: "fast-pool", source: "explicit" },
  gpu_count: 0, gpu_devices: [], autostart: "on", secure_boot: true, nesting: null, privileged: null,
  interfaces: [],
};

async function open(page, role, options = {}) {
  await authenticate(page.context(), role);
  const api = await installApiFixtures(page, role, { monitoringInstanceList: true, ...options });
  const listed = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/api/v1/instances"));
  await page.goto("/inventory/monitoring");
  await listed;
  await page.getByRole("button", { name: /^Open resource details for tenant-owned-vm/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Specifications" })).toBeVisible();
  // A field's <dt> is its label and the <dd> beside it the value.
  const field = (label) => dialog.locator("dl > div").filter({ has: page.locator("dt").getByText(label, { exact: true }) }).locator("dd");
  return { api, dialog, field };
}

test("a running instance shows its specification, its addresses and its live usage", async ({ page }, testInfo) => {
  const { api, dialog, field } = await open(page, "partner", {
    byteUnits: "binary",
    instancePatch: {
      config: { "image.os": "ubuntu", "image.version": "26.04" },
      effective: {
        ...KNOWN,
        cpu: { value: "0-3", source: "inherited" },
        gpu_count: 1, gpu_devices: ["gpu0"],
        interfaces: [
          { ...NIC, name: "eth0", network: "tenant-net", mac: "00:16:3e:00:00:20", ipv4: ["10.0.0.20"], ipv6: ["2001:db8::20"] },
          { ...NIC, name: "eth1", parent: "br-storage", fixed_ipv4: "198.51.100.9", ipv4: ["198.51.100.9", "198.51.100.77"], ipv6: [] },
          { ...NIC, name: "eth2" },
        ],
      },
    },
  });
  await expect(field("vCPU")).toHaveText(/4 vCPUs.*Pinned to 0-3 · From a profile/);
  await expect(field("Memory")).toHaveText(/8 GiB.*From a profile/);
  await expect(field("Root Disk")).toHaveText(/80 GiB.*Pool fast-pool · Set on this instance/);
  await expect(field("GPU")).toHaveText(/1 GPU.*gpu0/);
  await expect(field("Operating System")).toHaveText("Ubuntu 26.04");
  await expect(field("Architecture")).toHaveText("x86_64");
  await expect(field("Autostart")).toHaveText("On");
  await expect(field("Secure Boot")).toHaveText("On");
  await expect(field("IPv4").nth(0)).toHaveText(/10\.0\.0\.20.*DHCP/);
  await expect(field("IPv4").nth(1)).toHaveText(/198\.51\.100\.9.*Static.*198\.51\.100\.77.*DHCP/);
  // An interface whose addresses were not read is not one without an address.
  await expect(field("IPv4").nth(2)).toHaveText("Not reported");
  await expect(field("Network").nth(2)).toHaveText("Not reported");
  await expect(field("MAC Address").nth(2)).toHaveText("Not reported");
  await expect(field("IPv6").nth(1)).toHaveText("No address");
  await expect(field("Network").nth(1)).toHaveText("br-storage");

  // The second sample makes vCPU measurable; memory and disk are known from the first.
  await expect(dialog.getByText("22.5%", { exact: true })).toBeVisible({ timeout: 8_000 });
  await expect(dialog.getByText("3 of 8 GiB", { exact: true })).toBeVisible();
  await expect(dialog.getByText("42", { exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await capture(page, testInfo, "instance-overview-running");

  // Any tab without live readings ends the polling.
  await dialog.getByRole("tab", { name: "Devices" }).click();
  await page.waitForTimeout(500);
  const left = api.metricsCalls.length;
  await page.waitForTimeout(5_500);
  expect(api.metricsCalls).toHaveLength(left);
  await expectCleanHarness(api);
});

test("what the cluster did not report is never shown as unlimited, none or zero", async ({ page }) => {
  const { api, dialog, field } = await open(page, "partner", { instancePatch: { effective: null } });
  for (const label of ["vCPU", "Memory", "Root Disk", "GPU", "Autostart", "Secure Boot"]) {
    await expect(field(label), label).toHaveText("Not reported");
  }
  await expect(dialog.getByText("No limit", { exact: true })).toHaveCount(0);
  await expectCleanHarness(api);
});

test("a stopped container keeps its specification and shows no live usage", async ({ page }) => {
  const { api, dialog, field } = await open(page, "partner", {
    instanceStatus: "Stopped",
    instancePatch: {
      type: "container",
      effective: {
        ...KNOWN,
        cpu: { value: null, source: "unlimited" }, memory: { value: "50%", source: "explicit" },
        root_disk: { value: null, pool: "fast-pool", source: "pool_default" },
        autostart: "unset", secure_boot: null, nesting: true, privileged: false,
        interfaces: [{ ...NIC, name: "eth0", network: "tenant-net" }],
      },
    },
  });
  await expect(field("vCPU")).toHaveText("No limit");
  await expect(field("Memory")).toHaveText(/50% of host memory/);
  await expect(field("Root Disk")).toHaveText(/Pool default.*Pool fast-pool/);
  await expect(field("Autostart")).toHaveText(/Not set.*Returns to its last state/);
  await expect(field("Nesting")).toHaveText("On");
  await expect(field("Privileged")).toHaveText("Off");
  await expect(field("Secure Boot")).toHaveCount(0);
  await expect(field("IPv4")).toHaveText("Known while running");
  await expect(dialog.getByRole("heading", { name: "Live Usage" })).toHaveCount(0);
  await expectCleanHarness(api);
});

test("a virtual machine without its agent says so, and a failed refresh keeps the last readings", async ({ page }) => {
  const { fullMetrics } = { fullMetrics: require("./support/api-fixture-data.cjs").instanceMetrics };
  const { api, dialog } = await open(page, "partner", {
    instanceMetrics: () => ({
      ...fullMetrics(2), guest_agent: "unreachable", cpu_sample_status: "unavailable",
      unavailable_sections: ["cpu", "memory", "processes"],
    }),
  });
  await expect(dialog.getByText("Needs the guest agent", { exact: true })).toHaveCount(3);
  await expect(dialog.getByText(/^24(\.00)? GiB used$/)).toBeVisible();
  api.metricsMode = "unavailable";
  await expect(dialog.getByText("Cluster did not answer. Showing the last readings.")).toBeVisible({ timeout: 12_000 });
  await expect(dialog.getByText(/^24(\.00)? GiB used$/)).toBeVisible();
  await expectCleanHarness(api);
});

test("a live reading that never arrived keeps its reason across retries", async ({ page }) => {
  const { api, dialog } = await open(page, "partner", { metricsMode: "unavailable" });
  const reason = dialog.getByText(/^Cluster did not answer\. /);
  await expect(reason).toBeVisible({ timeout: 12_000 });
  // Sampled over a retry: the text must not fall back to the loading line in between.
  const seen = new Set();
  for (let i = 0; i < 28; i += 1) {
    seen.add(await dialog.getByText("Reading live usage…").count());
    await page.waitForTimeout(250);
  }
  expect([...seen]).toEqual([0]);
  await expectCleanHarness(api);
});
