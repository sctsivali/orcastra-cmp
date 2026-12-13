#!/usr/bin/env node
// Published advisories against the dependencies this repository ships, read at check time.
//
// A lockfile that was clean when it was written goes stale on its own: an advisory published next
// week names a version pinned today. This reads the live databases on every run, so a push learns
// about it instead of a customer.
//
//   frontend runtime packages   npm audit --omit=dev     every severity fails
//   frontend build tooling      npm audit (dev only)     high and critical fail, the rest is listed
//   backend packages            OSV, for every pin in backend/constraints.txt; every severity fails
//
// A finding that cannot be fixed yet goes in advisory-allowlist.json with a reason and an expiry
// date; an expired entry fails, so an exception is revisited rather than forgotten. A database
// that does not answer fails the check: no answer is not a clean answer.
//
//   node scripts/checks/check-dependency-advisories.mjs [repo-root]

import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = process.argv.slice(2).find((a) => !a.startsWith('--')) ?? join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const allowPath = join(root, 'scripts', 'checks', 'advisory-allowlist.json');
const today = new Date().toISOString().slice(0, 10);

const failures = [];
const notes = [];

function loadAllowlist() {
  if (!existsSync(allowPath)) return new Map();
  const entries = JSON.parse(readFileSync(allowPath, 'utf8'));
  const allowed = new Map();
  for (const entry of entries) {
    if (!entry.id || !entry.reason || !entry.expires) {
      failures.push(`advisory-allowlist.json: every entry needs id, reason and expires (${JSON.stringify(entry)})`);
      continue;
    }
    if (entry.expires < today) {
      failures.push(`advisory-allowlist.json: ${entry.id} expired on ${entry.expires}; fix it or renew the reason`);
      continue;
    }
    allowed.set(entry.id, entry);
  }
  return allowed;
}

const allowed = loadAllowlist();

function npmAudit(omitDev) {
  const args = ['audit', '--package-lock-only', '--json'];
  if (omitDev) args.push('--omit=dev');
  let out;
  try {
    out = execFileSync('npm', args, { cwd: join(root, 'frontend'), encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 120_000 });
  } catch (error) {
    // npm audit exits non-zero when it finds something; its JSON is still on stdout.
    out = error.stdout;
    if (!out) throw new Error(`npm audit did not answer: ${String(error.stderr || error.message).split('\n')[0]}`);
  }
  const report = JSON.parse(out);
  if (report.error) throw new Error(`npm audit did not answer: ${report.error.summary || report.error.code}`);
  const found = [];
  for (const [name, vuln] of Object.entries(report.vulnerabilities || {})) {
    for (const via of vuln.via || []) {
      if (typeof via !== 'object') continue;
      const id = String(via.url || '').split('/').pop() || String(via.source);
      found.push({ id, name, severity: via.severity, title: via.title, range: via.range });
    }
  }
  return found;
}

async function osvPython() {
  const constraints = join(root, 'backend', 'constraints.txt');
  const pins = [];
  for (const raw of readFileSync(constraints, 'utf8').split('\n')) {
    const line = raw.split('#')[0].trim();
    const match = /^([A-Za-z0-9_.\-[\]]+)==([^;\s]+)/.exec(line);
    if (match) pins.push({ name: match[1].replace(/\[.*\]/, ''), version: match[2] });
  }
  if (pins.length === 0) throw new Error('backend/constraints.txt lists no pinned package');
  const body = { queries: pins.map((p) => ({ package: { name: p.name, ecosystem: 'PyPI' }, version: p.version })) };
  let lastError;
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try {
      const response = await fetch('https://api.osv.dev/v1/querybatch', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(30_000),
      });
      if (!response.ok) throw new Error(`OSV answered HTTP ${response.status}`);
      const { results } = await response.json();
      const found = [];
      results.forEach((result, i) => {
        for (const vuln of result.vulns || []) found.push({ id: vuln.id, name: pins[i].name, version: pins[i].version });
      });
      return { pins: pins.length, found };
    } catch (error) {
      lastError = error;
      await new Promise((resolve) => setTimeout(resolve, attempt * 2000));
    }
  }
  throw new Error(`OSV did not answer: ${lastError?.message ?? lastError}`);
}

function judge(label, findings, failsOn) {
  for (const f of findings) {
    if (allowed.has(f.id)) {
      notes.push(`allowed  ${label}: ${f.name} ${f.id} (${allowed.get(f.id).reason}; until ${allowed.get(f.id).expires})`);
      continue;
    }
    const line = `${label}: ${f.name}${f.version ? ` ${f.version}` : ''} ${f.id}${f.severity ? ` [${f.severity}]` : ''}${f.title ? ` ${f.title}` : ''}`;
    if (failsOn(f)) failures.push(line);
    else notes.push(`listed   ${line}`);
  }
}

try {
  const runtime = npmAudit(true);
  const runtimeIds = new Set(runtime.map((f) => `${f.name}:${f.id}`));
  const everything = npmAudit(false);
  const tooling = everything.filter((f) => !runtimeIds.has(`${f.name}:${f.id}`));
  judge('frontend runtime', runtime, () => true);
  judge('frontend tooling', tooling, (f) => f.severity === 'high' || f.severity === 'critical');
  const python = await osvPython();
  judge('backend', python.found, () => true);
  for (const note of notes) console.log(note);
  if (failures.length > 0) {
    console.error('dependency advisories: FAILED\n');
    for (const failure of failures) console.error(`  - ${failure}`);
    console.error('\nUpgrade the package, or record a reasoned, dated exception in scripts/checks/advisory-allowlist.json.');
    process.exit(1);
  }
  console.log(`dependency advisories: none open (npm runtime ${runtime.length === 0 ? 'clean' : 'allowed'}, ${python.pins} backend pins read from OSV)`);
} catch (error) {
  console.error(`dependency advisories: FAILED\n\n  - ${error.message}\n\nThe advisory databases must answer for this check to pass.`);
  process.exit(1);
}
