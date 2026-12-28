const { expect, test } = require("@playwright/test");
const { authenticate, installApiFixtures } = require("./support/fixtures.cjs");

// The page states who a new cluster will belong to, asks when that is not for it to assume, and sends
// exactly what it shows.

const OWN = { organization_id: null, name: null, runs: false, added_by: null };
const LAB = { organization_id: 7, name: "Lab Team", runs: true, added_by: null };
const MEMBER_OF_LAB = { ...LAB, runs: false, added_by: "budi@example.test" };
const NORTH = {
  organization_id: 9, name: "Northern Regional Infrastructure and Platform Operations Team", runs: false,
  added_by: "somebody.with.a.long.address@operations.example.test",
};
const SYNCED = { organization_id: 11, name: "Synced Team", runs: true, added_by: "An integration" };

async function openRegister(page, context, places) {
  await authenticate(context, "partner");
  await installApiFixtures(page, "partner");
  const registrations = [];
  await page.route(/\/api\/v1\/clusters\/certificate-lifetimes$/, (route) => route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.route(/\/api\/v1\/clusters\/registration-organizations$/, (route) =>
    places ? route.fulfill({ json: places }) : route.fulfill({ status: 503, json: { detail: "down" } }));
  await page.route(/\/api\/v1\/clusters\/register$/, async (route) => {
    const body = route.request().postDataJSON();
    registrations.push(body);
    const known = places ? places.options : [LAB];
    const place = known.find((option) => option.organization_id === (body.organization_id ?? null)) ?? LAB;
    await route.fulfill({
      status: 201,
      json: {
        success: true, message: "Certificate generated!", cluster_id: body.cluster_id, status: "not_authorized",
        certificate_generated: true, trust_added: false,
        certificate: "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
        organization_id: place.organization_id, organization_name: place.name, own_name: place.organization_id === null,
      },
    });
  });
  await page.goto("/register-node");
  return registrations;
}

async function fillAndSubmit(page) {
  await page.getByLabel("Cluster ID").fill("qa-owner");
  await page.getByLabel("Display Name").fill("QA Owner");
  await page.getByLabel("Endpoint").fill("https://203.0.113.40:8443");
  await page.getByRole("combobox", { name: /Region/ }).click();
  await page.getByPlaceholder(/Search/).fill("Aceh Selatan");
  await page.getByRole("option", { name: /Aceh Selatan/ }).first().click();
  // The list hands the keyboard back once it has closed, which a click sent sooner would lose to.
  await expect(page.getByPlaceholder(/Search/)).toHaveCount(0);
  await page.getByRole("button", { name: /Register Cluster/ }).click();
}

const picker = (page) => page.getByRole("combobox", { name: "Belongs To" });

test("somebody who runs one organization is told, not asked", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: LAB, options: [LAB] });
  await expect(page.getByText("Everyone who runs Lab Team can manage this cluster.")).toBeVisible();
  await expect(picker(page)).toHaveCount(0);
  await fillAndSubmit(page);
  await expect(page.getByText("This cluster belongs to Lab Team.")).toBeVisible();
  expect(registrations[0].organization_id).toBe(7);
});

test("a member who picks nothing keeps the cluster under their own name", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: OWN, options: [OWN, MEMBER_OF_LAB] });
  await expect(picker(page)).toContainText("Your account only");
  await expect(page.getByText("Only you and administrators can manage this cluster.")).toBeVisible();
  await fillAndSubmit(page);
  await expect(page.getByText("This cluster belongs to your account only.")).toBeVisible();
  expect(registrations[0]).toMatchObject({ own_name: true });
  expect(registrations[0]).not.toHaveProperty("organization_id");
});

test("picking an organization says who takes over, and sends it", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: OWN, options: [OWN, MEMBER_OF_LAB, NORTH] });
  await picker(page).click();
  await page.getByRole("option", { name: NORTH.name }).click();
  await expect(page.getByText(/only they can change or remove it\. somebody\.with/)).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await fillAndSubmit(page);
  await expect(page.getByText(`This cluster belongs to ${NORTH.name}.`)).toBeVisible();
  expect(registrations[0].organization_id).toBe(9);
  expect(registrations[0]).not.toHaveProperty("own_name");
});

test("somebody else made them a partner, so they have to say, and nothing is sent before", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: null, options: [OWN, SYNCED] });
  await expect(picker(page)).toContainText("Not chosen yet");
  await expect(page.getByText(/Somebody else added you to an organization/)).toBeVisible();
  await fillAndSubmit(page);
  await expect(page.getByText("Choose who this cluster belongs to")).toBeVisible();
  await expect(picker(page)).toBeFocused();
  await expect(picker(page)).toHaveAttribute("aria-invalid", "true");
  expect(registrations).toHaveLength(0);

  await picker(page).click();
  await page.getByRole("option", { name: "Synced Team" }).click();
  await expect(page.getByText("Choose who this cluster belongs to")).toHaveCount(0);
  await expect(page.getByText("Everyone who runs Synced Team can manage this cluster. An integration added you to it.")).toBeVisible();
  await page.getByRole("button", { name: /Register Cluster/ }).click();
  await expect(page.getByText("This cluster belongs to Synced Team.")).toBeVisible();
  expect(registrations).toHaveLength(1);
  expect(registrations[0].organization_id).toBe(11);
});

test("going back to their own name sends their own name", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: null, options: [OWN, SYNCED] });
  for (const name of ["Synced Team", "Your account only"]) {
    await picker(page).click();
    await page.getByRole("option", { name }).click();
  }
  await fillAndSubmit(page);
  await expect.poll(() => registrations.length).toBe(1);
  expect(registrations[0]).toMatchObject({ own_name: true });
  expect(registrations[0]).not.toHaveProperty("organization_id");
});

test("a list that does not load still registers, and the answer names the holder", async ({ page, context }) => {
  const registrations = await openRegister(page, context, null);
  await expect(page.getByText(/organizations could not be loaded/)).toBeVisible();
  await fillAndSubmit(page);
  await expect(page.getByText("This cluster belongs to Lab Team.")).toBeVisible();
  expect(registrations[0]).not.toHaveProperty("organization_id");
});

test("Register Anyway keeps the organization that was refused, whatever is picked since", async ({ page, context }) => {
  const registrations = await openRegister(page, context, { default: OWN, options: [OWN, MEMBER_OF_LAB, NORTH] });
  await page.route(/\/api\/v1\/clusters\/register$/, (route) => {
    const body = route.request().postDataJSON();
    if (body.same_server_confirmed) return route.fallback();
    return route.fulfill({
      status: 409,
      json: { detail: {
        error: "server_already_registered", message: "This server is already registered under another Cluster ID.",
        same_as: [{ cluster_id: "prod-main", by: "address", trusted: true }],
      } },
    });
  });
  await picker(page).click();
  await page.getByRole("option", { name: NORTH.name }).click();
  await fillAndSubmit(page);
  const anyway = page.getByRole("button", { name: "Register Anyway as qa-owner" });
  await expect(anyway).toBeVisible();
  await picker(page).click();
  await page.getByRole("option", { name: "Your account only" }).click();
  await anyway.click();
  await expect(page.getByText(`This cluster belongs to ${NORTH.name}.`)).toBeVisible();
  expect(registrations).toHaveLength(1);
  expect(registrations[0].organization_id).toBe(9);
  expect(registrations[0]).not.toHaveProperty("own_name");
});
