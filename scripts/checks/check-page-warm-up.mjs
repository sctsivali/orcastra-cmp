// The sidebar's warm-up fills the cache entries the pages read, for every menu, from cached answers.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "frontend", "src");
const read = (path) => readFileSync(join(root, path), "utf8");
const failures = [];

// Menus with nothing worth warming, each with the reason.
const EXEMPT = {
  "/inventory/sessions": "answers from this dashboard's own store in milliseconds",
  "/inventory/warnings/host-health": "probes the dashboard's dependencies, so it runs only when asked",
};

const nav = read("components/sidebar/nav-config.tsx");
const warm = read("components/sidebar/warm-routes.ts");
const api = read("lib/api.ts");
const hrefs = [...nav.matchAll(/href: "([^"]+)"/g)].map((match) => match[1]);
if (hrefs.length < 20) failures.push(`only ${hrefs.length} menus found in nav-config.tsx; the parser is out of date`);
for (const href of hrefs) {
  const warmed = warm.includes(`"${href}": `);
  if (!warmed && !EXEMPT[href]) failures.push(`${href} has no warm-up in warm-routes.ts and no stated exemption`);
  if (warmed && EXEMPT[href]) failures.push(`${href} is both warmed and exempt`);
}
// An endpoint without a response cache reads every cluster, so it is warmed on hover only.
const live = [...(warm.match(/LIVE_ROUTES[^[]*\[([^\]]*)\]/)?.[1] ?? "").matchAll(/"([^"]+)"/g)].map((match) => match[1]);
for (const [href, group] of [["/inventory/server", "server"], ["/inventory/identities", "identities"], ["/inventory/groups", "groups"]]) {
  if (warm.includes(`api.${group}.list`) && !live.includes(href)) failures.push(`${href} is not cached on the server and must stay in LIVE_ROUTES`);
}
if (!/!LIVE_ROUTES\.has\(candidate\)/.test(read("components/sidebar/use-idle-warm-up.ts"))) {
  failures.push("the idle warm-up no longer skips LIVE_ROUTES");
}
if (/fresh: true/.test(warm)) failures.push("a warm-up asks for fresh data, which reads every cluster");
if (/queryKey: \[|warm\(\s*\[/.test(warm)) failures.push("a warm-up uses a literal query key instead of the page's own factory");

// Old data is accepted for a whole-fleet page only, never for a read narrowed to a form's cluster.
if (!/narrowedBy\.some\(Boolean\) \? undefined : CONFIG_MAX_STALE_S/.test(api)) {
  failures.push("configStaleness no longer refuses old data for a narrowed read");
}
for (const [endpoint, call] of [
  ["/networks", "configStaleness(host, project)"],
  ["/profiles", "configStaleness(host, project)"],
  ["/network-acls", "configStaleness(host, project)"],
]) {
  if (!api.includes(`fetchRead(withQuery("${endpoint}", { host, project }), opts, undefined, ${call})`)) {
    failures.push(`${endpoint} does not take its accepted age from configStaleness`);
  }
}
if (!/maxStaleSeconds && !opts\.fresh/.test(api)) failures.push("a refresh must not also accept old data");
if (/return \{ \.\.\.query, refreshNow \}/.test(read("hooks/use-refreshable-query.ts"))) {
  failures.push("useRefreshableQuery spreads its result, which renders every list on each poll");
}

if (failures.length) {
  console.error("Page warm-up contract failed:\n  " + failures.join("\n  "));
  process.exit(1);
}
console.log(`page warm-up: ${hrefs.length} menus covered`);
