#!/usr/bin/env node
// Settings > Account names the browser each sign-in came from. A browser family that also claims
// another's token (Edge, Opera and Samsung Internet say "Chrome", Chrome says "Safari") must not
// read as the other one, or a person checking for a sign-in they do not recognise is misled. This
// compiles frontend/src/lib/user-agent.ts standalone and pins the mapping.
//
// Run: node scripts/checks/check-user-agent.mjs [repo-root]

import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { compileStandalone } from './standalone-ts.mjs';

const root = process.argv[2] ?? join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const { module, cleanup } = await compileStandalone(root, 'user-agent.ts', 'user-agent');
const { describeUserAgent } = module;

const CASES = [
  ['Firefox on Linux', 'Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0', 'Firefox 133 on Linux'],
  ['Chrome on Windows', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.85 Safari/537.36',
    'Chrome 131 on Windows'],
  ['Edge is not Chrome', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.85 Safari/537.36 Edg/131.0.2903.86',
    'Edge 131 on Windows'],
  ['Opera is not Chrome', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.6723.92 Safari/537.36 OPR/115.0.5322.68',
    'Opera 115 on macOS'],
  ['Safari on macOS', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Safari/605.1.15',
    'Safari 18 on macOS'],
  ['Safari on iPhone', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1',
    'Safari 18 on iOS'],
  ['Chrome on iPhone', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1',
    'Chrome 131 on iOS'],
  ['Samsung Internet on Android', 'Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.6261.105 Mobile Safari/537.36',
    'Samsung Internet 26 on Android'],
  ['Android is not Linux', 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.85 Mobile Safari/537.36',
    'Chrome 131 on Android'],
  ['ChromeOS', 'Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.85 Safari/537.36',
    'Chrome 131 on ChromeOS'],
  ['a headless test browser still names its family', 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.6778.85 Safari/537.36',
    'Chrome 131 on Linux'],
  ['a command-line client is unknown', 'curl/8.5.0', null],
  ['a server-side fetch is unknown', 'node', null],
  ['nothing sent', '', null],
  ['missing', null, null],
  ['whitespace only', '   ', null],
];

let failed = 0;
try {
  for (const [why, input, expected] of CASES) {
    const actual = describeUserAgent(input);
    if (actual !== expected) {
      failed += 1;
      console.error(`FAIL ${why}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
    }
  }
} finally {
  cleanup();
}
if (failed) {
  console.error(`check-user-agent: ${failed} of ${CASES.length} cases failed`);
  process.exit(1);
}
console.log(`check-user-agent: ${CASES.length} cases pass`);
